"""
Stream QoE Lab - 用户态可控劣化代理 (netem-proxy) v0.1

为什么不用 tc / netem / clumsy：
- Windows 上 tc 需要 WSL2，clumsy 需要安装 WinDivert 内核驱动
- 二者都会改动系统网络栈，且「配置了」和「实际生效了」之间缺少证据
- 本代理是纯用户态 TCP 转发，劣化参数即代码行为，可逐字节核验，且不触碰系统

能模拟的维度：
  delay   : 单向固定延迟（双向各施加一次）
  jitter  : 延迟随机抖动（均匀分布 ±jitter）
  rate    : 吞吐上限（token bucket，字节级限速）

不能模拟的维度（必须诚实标注）：
  loss    : TCP 上无法真实丢包——丢字节会破坏流，丢段由内核重传处理，
            本代理不模拟 packet loss。丢包实验需要 RTSP over UDP，v0.2 再加。
  reorder : 未实现（顺序转发保证 RTSP 合法）

用法:
  python src/control/netem_proxy.py --listen 8555 --upstream 8554 --delay-ms 200 --rate-kbps 500
"""

import argparse
import asyncio
import json
import random
import signal
import time
from pathlib import Path


class RateLimiter:
    """
    token bucket，按字节限速。rate_bytes_per_s<=0 表示不限速。

    v0.2 修复（外部评审指出）：v0.1 的 consume() 要求「攒满整个 chunk 的令牌才转发」，
    又为了避免 50KB 桶小于 64KB 读块而死锁，把桶放大到 256KB。这在 2Mbps 下等于允许
    约 1 秒目标流量的瞬时突发，不再是一条平滑的限速链路，等于用一种失真换掉另一种失真。

    现在改为「按可用令牌部分转发」：
      - 桶容量固定为对应 BURST_S 秒目标速率（默认 100ms），突发上限有明确语义；
      - 单次读取块可以被切成多个小段分别转发，不再要求凑满整块；
      - 因此不存在「令牌上限恒小于单次请求量」的死锁，也不需要放大桶来回避它。
    """

    BURST_S = 0.1        # 桶容量对应的突发时长，即最大瞬时突发 = 100ms 目标流量
    MIN_CAP = 8192.0     # 极低速率下保证能前进的最小令牌上限（字节）

    def __init__(self, rate_kbps: float):
        self.rate = (rate_kbps * 1000.0 / 8.0) if rate_kbps and rate_kbps > 0 else 0.0
        self.tokens = 0.0
        self.last = time.monotonic()
        self.lock = asyncio.Lock()
        self.cap = max(self.rate * self.BURST_S, self.MIN_CAP) if self.rate > 0 else 0.0

    async def reserve(self, want: int) -> int:
        """申请发送额度，返回当前可立即发送的字节数（>=1，且 <=want）。不足时等到达标。"""
        if self.rate <= 0:
            return want
        while True:
            async with self.lock:
                now = time.monotonic()
                self.tokens = min(self.tokens + (now - self.last) * self.rate, self.cap)
                self.last = now
                if self.tokens >= 1.0:
                    n = int(min(self.tokens, want))
                    if n < 1:
                        n = 1
                    self.tokens -= n
                    return n
                deficit = 1.0 - self.tokens
            await asyncio.sleep(min(max(deficit / self.rate, 0.001), 0.02))


class NetemProxy:
    def __init__(self, listen_port: int, upstream_host: str, upstream_port: int,
                 delay_ms: float, jitter_ms: float, rate_kbps: float):
        self.listen_port = listen_port
        self.upstream = (upstream_host, upstream_port)
        self.delay_ms = delay_ms
        self.jitter_ms = jitter_ms
        self.limiter_up = RateLimiter(rate_kbps)    # 客户端 -> 服务端
        self.limiter_down = RateLimiter(rate_kbps)  # 服务端 -> 客户端
        self.stats = {
            "connections": 0,
            "bytes_c2s": 0,
            "bytes_s2c": 0,
            "applied": {
                "delay_ms": delay_ms,
                "jitter_ms": jitter_ms,
                "rate_kbps": rate_kbps,
                "rate_bucket_cap_bytes": round(self.limiter_down.cap) if self.limiter_down.cap else 0,
                "rate_burst_semantics": ("token bucket, cap = 100ms of target rate, partial-forward")
                                          if self.limiter_down.cap else "unlimited",
                "rate_limit_direction": "both (c2s and s2c)",
                "loss_pct": 0,
                "loss_supported": False,
                "loss_note": "TCP 转发无法真实丢包，丢包实验需 RTSP/UDP (v0.2)",
            },
        }

    def _chunk_delay(self) -> float:
        d = self.delay_ms
        if self.jitter_ms:
            d += random.uniform(-self.jitter_ms, self.jitter_ms)
        return max(d, 0.0) / 1000.0

    async def _pump(self, reader, writer, limiter: RateLimiter, counter_key: str):
        """
        收发解耦：读取端持续读并给每个 chunk 打上「最早可发送时刻」，
        发送端等到时刻再发。这样延迟是流水线式的，不会因为 await sleep
        串行阻塞读取端而额外压制吞吐（第一版实现有这个缺陷，已修）。
        限速在读取端施加——吞吐受限本来就应该表现为「读得慢」。
        """
        queue: asyncio.Queue = asyncio.Queue(maxsize=512)

        async def reader_task():
            try:
                while True:
                    chunk = await reader.read(65536)
                    if not chunk:
                        break
                    # 按可用令牌把读块切段转发：单段拿不到足够令牌时只发一部分，
                    # 不做「攒满整块」的等待，因此低速档位也不会死锁。
                    off = 0
                    while off < len(chunk):
                        n = await limiter.reserve(len(chunk) - off)
                        await queue.put((time.monotonic() + self._chunk_delay(),
                                         chunk[off:off + n]))
                        off += n
            except (ConnectionResetError, asyncio.IncompleteReadError, BrokenPipeError):
                pass
            finally:
                await queue.put(None)

        async def writer_task():
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    release_at, chunk = item
                    gap = release_at - time.monotonic()
                    if gap > 0:
                        await asyncio.sleep(gap)
                    writer.write(chunk)
                    await writer.drain()
                    self.stats[counter_key] += len(chunk)
            except (ConnectionResetError, BrokenPipeError):
                pass

        try:
            await asyncio.gather(reader_task(), writer_task())
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def handle(self, client_reader, client_writer):
        self.stats["connections"] += 1
        try:
            up_reader, up_writer = await asyncio.open_connection(*self.upstream)
        except OSError:
            client_writer.close()
            return
        await asyncio.gather(
            self._pump(client_reader, up_writer, self.limiter_up, "bytes_c2s"),
            self._pump(up_reader, client_writer, self.limiter_down, "bytes_s2c"),
        )

    async def serve(self):
        server = await asyncio.start_server(self.handle, "127.0.0.1", self.listen_port)
        async with server:
            await server.serve_forever()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen", type=int, default=8555)
    ap.add_argument("--upstream-host", default="127.0.0.1")
    ap.add_argument("--upstream", type=int, default=8554)
    ap.add_argument("--delay-ms", type=float, default=0.0)
    ap.add_argument("--jitter-ms", type=float, default=0.0)
    ap.add_argument("--rate-kbps", type=float, default=0.0)
    ap.add_argument("--stats-file", default="")
    args = ap.parse_args()

    proxy = NetemProxy(args.listen, args.upstream_host, args.upstream,
                       args.delay_ms, args.jitter_ms, args.rate_kbps)

    stats_path = Path(args.stats_file) if args.stats_file else None

    def dump_stats() -> None:
        if stats_path is None:
            return
        try:
            stats_path.write_text(json.dumps(proxy.stats, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    async def flusher():
        while True:
            await asyncio.sleep(0.5)
            dump_stats()

    async def runner():
        tasks = [asyncio.create_task(proxy.serve())]
        if stats_path:
            tasks.append(asyncio.create_task(flusher()))
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            pass

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        pass
    finally:
        dump_stats()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
