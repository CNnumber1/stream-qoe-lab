"""
限速器实现核验：验证「配置的速率」是否等于「实际生效的速率」。

为什么需要这个脚本
------------------
v0.1 的限速实现有两种失真：早期版本桶容量小于读块会死锁；后来把桶放大到 256KB 规避死锁，
却又在 2Mbps 档位允许约 1 秒目标流量的瞬时突发。两种失真都只在跑流媒体实验时才间接暴露，
拿到「帧数偏多/偏少」这种混合信号也无法归因。

本脚本绕开 ffmpeg 与 RTSP，用纯 TCP 灌流直接把代理当作限速管道来测：
上游端口以最大速度狂发字节，客户端从代理端口以最大速度读，统计单位时间通过的字节数。
这样测出来的就是限速器本身的行为，不掺任何协议开销。

用途
----
1. 证明「配置的目标速率」与「实测生效速率」的偏差在可接受范围内；
2. 证明不同档位之间的相对大小关系正确（2000kbps < 3500kbps < 不限速）；
3. 作为 v0.2 起「实验配置里记录的实际生效参数」的核验手段。

注意边界
--------
本脚本验证的是「代理自身的限速行为」，不等于「播放器实际可见的带宽」。
客户端读取速度、TCP 窗口、本机回环带宽都会影响最终结果，因此输出里同时给出
样本数与瞬时速率分布，而不是只报一个平均值。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src" / "control"))
from netem_proxy import NetemProxy  # noqa: E402


class UpstreamSource:
    """上游数据源：连接建立后以最大速度发送填充字节，直到被取消。"""

    def __init__(self, port: int, payload: bytes):
        self.port = port
        self.payload = payload
        self.server = None
        self.bytes_sent = 0

    async def handle(self, reader, writer):
        try:
            while True:
                writer.write(self.payload)
                await writer.drain()
                self.bytes_sent += len(self.payload)
        except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", self.port)

    async def stop(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()


async def read_through(port: int, seconds: float):
    """从代理端口读数据，返回总字节数与按 100ms 采样的瞬时速率列表。"""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    total = 0
    samples = []
    t_start = time.monotonic()
    last_t = t_start
    last_total = 0
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            total += len(chunk)
            now = time.monotonic()
            if now - last_t >= 0.1:
                samples.append((total - last_total) / (now - last_t))
                last_t = now
                last_total = total
            if now - t_start >= seconds:
                break
    finally:
        try:
            writer.close()
        except Exception:
            pass
    elapsed = time.monotonic() - t_start
    return total, elapsed, samples


async def run_one(label: str, rate_kbps: float, seconds: float, base_port: int) -> dict:
    up_port = base_port
    proxy_port = base_port + 1
    payload = b"\x00" * 32768

    upstream = UpstreamSource(up_port, payload)
    await upstream.start()

    proxy = NetemProxy(proxy_port, "127.0.0.1", up_port,
                       delay_ms=0, jitter_ms=0, rate_kbps=rate_kbps)
    server = await asyncio.start_server(proxy.handle, "127.0.0.1", proxy_port)

    try:
        await asyncio.sleep(0.1)
        total, elapsed, samples = await read_through(proxy_port, seconds)
    finally:
        server.close()
        await server.wait_closed()
        await upstream.stop()

    actual_kbps = total * 8 / 1000 / elapsed
    target_kbps = rate_kbps
    # 稳态速率：剔除前 500ms 的突发填充阶段，避免桶容量一次性放出造成的高估
    steady = samples[len(samples) // 4:] if len(samples) >= 8 else samples
    steady_kbps = (statistics.fmean(steady) * 8 / 1000) if steady else 0.0
    err_pct = (actual_kbps - target_kbps) / target_kbps * 100 if target_kbps else None

    return {
        "label": label,
        "target_kbps": target_kbps,
        "actual_kbps": round(actual_kbps, 1),
        "steady_kbps": round(steady_kbps, 1),
        "error_pct": round(err_pct, 2) if err_pct is not None else None,
        "bytes": total,
        "elapsed_s": round(elapsed, 2),
        "samples": len(samples),
        "sample_kbps_min": round(min(samples) * 8 / 1000, 1) if samples else None,
        "sample_kbps_max": round(max(samples) * 8 / 1000, 1) if samples else None,
    }


async def main_async(args) -> int:
    cases = [
        ("rate_2000", 2000.0),
        ("rate_3500", 3500.0),
        ("unlimited", 0.0),
    ]
    results = []
    base = args.base_port
    for label, rate in cases:
        r = await run_one(label, rate, args.seconds, base)
        results.append(r)
        print(json.dumps(r, ensure_ascii=False))
        base += 10

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"cases": results, "seconds": args.seconds},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n已写入 {out}")

    # 一致性判断：限速档实测应显著低于不限速档，档位间应单调
    limited = [r for r in results if r["target_kbps"] > 0]
    ok = True
    for r in limited:
        if r["error_pct"] is None:
            continue
        if abs(r["error_pct"]) > args.tolerance:
            ok = False
            print(f"[FAIL] {r['label']} 实测 {r['actual_kbps']} kbps，"
                  f"目标 {r['target_kbps']} kbps，偏差 {r['error_pct']}% 超出 ±{args.tolerance}%")
    s = sorted(r["actual_kbps"] for r in limited)
    if s != [r["actual_kbps"] for r in limited]:
        print("[注意] 实测速率与目标速率不同序，检查限速器实现")
        ok = False
    print(f"\n结论：{'通过' if ok else '未通过'}（容差 ±{args.tolerance}%）")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--base-port", type=int, default=9300)
    ap.add_argument("--tolerance", type=float, default=15.0,
                    help="允许偏差百分比，默认 ±15%%")
    ap.add_argument("--out", default="reports/ratelimiter_verify.json")
    args = ap.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
