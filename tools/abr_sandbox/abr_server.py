"""ABR 沙盒的受限带宽 DASH 服务端（W4）。

与 tools/render_probe/server.py 的差别（为什么不能直接复用）：
1. render_probe 的限速是**每连接**限速。DASH 会同时开视频与音频两条连接，
   每连接限速会让实际可用带宽变成 2×kbps，ABR 策略对比的链路条件就不成立。
   本文件用**全局令牌桶**（所有连接共享同一条链路出口），
   保证对端看到的可用带宽就是 --kbps。
2. MIME 不同：DASH 需要 application/dash+xml + .m4s，render_probe 写死 video/mp4。
3. 需要请求级日志：ABR 策略的好坏要看"每个分片下多久"，因此把每个请求的
   path/字节数/起止时间（相对服务启动的毫秒）落成 jsonl，供 Python 侧复核。

口径边界：--kbps 是应用层平均速率限制，不产生队列排队时延与突发行为；
链路时延由外部 netem（veth-host egress）负责，两者叠加才是本批次的"弱网"。
"""

import argparse
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote

import mimetypes

mimetypes.add_type("application/dash+xml", ".mpd")
mimetypes.add_type("video/iso.segment", ".m4s")
mimetypes.add_type("video/mp4", ".mp4")


class GlobalRate:
    """全局令牌桶：容量 = 0.2s 带宽，阻塞式取令牌。

    支持**带宽时间表**（plan）：`[(t_s, kbps), ...]`，按服务运行时刻切换速率。
    这是 W4 的核心实验条件之一——BOLA 与纯吞吐策略的分野只出现在带宽**阶跃/波动**
    的链路上；恒定带宽下两者都会很快收敛到同一档位，测不出策略差异。

    用锁 + 睡眠实现，精度足够（限速器本身不是被测对象）。
    """

    def __init__(self, kbps: float, plan=None):
        self.plan = sorted(plan or [])
        self.kbps = float(kbps)
        self.t0 = time.perf_counter()
        self.rate = self._rate_at(0.0)
        self.cap = max(self.rate * 0.2, 4096.0)
        self.tokens = self.cap
        self.t = time.perf_counter()
        self.lock = threading.Lock()
        self.changes = []  # 记录实际切换点，便于事后核对

    def _rate_at(self, elapsed_s: float) -> float:
        kbps = self.kbps
        for (ts, k) in self.plan:
            if elapsed_s >= ts:
                kbps = float(k)
        return kbps * 1000.0 / 8.0

    def current_kbps(self, elapsed_s=None) -> float:
        if elapsed_s is None:
            elapsed_s = time.perf_counter() - self.t0
        if self.plan:
            kbps = self.kbps
            for (ts, k) in self.plan:
                if elapsed_s >= ts:
                    kbps = float(k)
            return kbps
        return self.kbps

    def take(self, n: int) -> None:
        if self.current_kbps() <= 0:
            return
        # 注意：块大小必须在**循环内**按当前 cap 截断。
        # 曾经在循环外截断一次，结果带宽时间表把 cap 从 62500 缩到 15000 时，
        # 已经按旧 cap 截断的 n=16384 永远大于 tokens 上限(15000)，
        # 该块既不返回也不报错 —— 服务端线程死在 take 里，客户端一直等，
        # 表现为「降速后一个分片都不再请求、播放永久卡住」。
        while True:
            with self.lock:
                elapsed = time.perf_counter() - self.t0
                new_rate = self._rate_at(elapsed)
                if new_rate != self.rate:
                    self.changes.append({"t_s": round(elapsed, 2),
                                         "from_kbps": round(self.rate * 8 / 1000.0, 1),
                                         "to_kbps": round(new_rate * 8 / 1000.0, 1)})
                    self.rate = new_rate
                    self.cap = max(self.rate * 0.2, 4096.0)
                    self.tokens = min(self.tokens, self.cap)
                if self.rate <= 0:  # 计划里写了 0kbps：视为不限速放行，避免除零
                    return
                want = min(n, self.cap)
                now = time.perf_counter()
                self.tokens = min(self.cap, self.tokens + (now - self.t) * self.rate)
                self.t = now
                if want <= self.tokens:
                    self.tokens -= want
                    return
                wait = (want - self.tokens) / self.rate
            time.sleep(min(max(wait, 0.001), 0.05))


class Logger:
    def __init__(self, path: str, t_start: float):
        self.path = path
        self.t_start = t_start
        self.lock = threading.Lock()
        self.fh = open(path, "w", encoding="utf-8")

    def log(self, rec: dict) -> None:
        with self.lock:
            self.fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self.fh.flush()

    def close(self) -> None:
        with self.lock:
            try:
                self.fh.close()
            except Exception:
                pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    root = "."
    rate: GlobalRate = None
    log: Logger = None
    result_path = "result.json"
    player_html = "abr_player.html"
    here = "."
    rate_limit_kbps = 0
    _result_lock = threading.Lock()

    def log_message(self, fmt, *args):
        pass

    def now_ms(self) -> float:
        return round((time.perf_counter() - self.log.t_start) * 1000.0, 3)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            return self._page()
        if u.path.startswith("/media/"):
            return self._media(unquote(u.path[len("/media/"):]))
        if u.path.startswith("/vendor/"):
            return self._vendor(unquote(u.path[len("/vendor/"):]))
        self.send_error(404)

    def _page(self):
        body = open(os.path.join(self.here, self.player_html), "rb").read()
        self._send_bytes(body, "text/html; charset=utf-8")

    def _vendor(self, rel):
        path = os.path.join(self.here, "vendor", rel.replace("/", os.sep))
        if not os.path.isfile(path):
            return self.send_error(404)
        ctype = mimetypes.guess_type(path)[0] or "application/javascript"
        with open(path, "rb") as f:
            body = f.read()
        self._send_bytes(body, ctype)

    def _send_bytes(self, body: bytes, ctype: str):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _media(self, rel):
        path = os.path.join(self.root, rel.replace("/", os.sep))
        if not os.path.isfile(path):
            return self.send_error(404)
        size = os.path.getsize(path)
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "") or "")
        start, end = 0, size - 1
        partial = False
        if m:
            partial = True
            start = int(m.group(1)) if m.group(1) else 0
            end = int(m.group(2)) if m.group(2) else size - 1
            end = min(end, size - 1)
        length = end - start + 1
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        t_req = self.now_ms()
        # 限速时按 50ms 时间片切片，否则一个 32KB 块就装下整段，限速失效
        if self.rate is not None and self.rate_limit_kbps > 0:
            chunk = max(512, int(self.rate_limit_kbps * 1000 / 8 * 0.05))
        else:
            chunk = 32 * 1024
        sent = 0
        status = "ok"
        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                buf = f.read(min(chunk, remaining))
                if not buf:
                    break
                if self.rate is not None:
                    self.rate.take(len(buf))
                try:
                    self.wfile.write(buf)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    status = "aborted"
                    break
                sent += len(buf)
                remaining -= len(buf)
        self.log.log({
            "path": rel,
            "range": [start, end],
            "bytes": sent,
            "t_start_ms": t_req,
            "t_end_ms": self.now_ms(),
            "status": status,
            "ctype": ctype,
            "kbps_now": (round(self.rate.current_kbps(), 1) if self.rate is not None else None),
        })

    def do_POST(self):
        if urlparse(self.path).path != "/report":
            return self.send_error(404)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {"error": "bad_json", "raw": raw.decode("utf-8", "replace")[:500]}
        with Handler._result_lock:
            with open(self.result_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="10.9.0.1")
    ap.add_argument("--port", type=int, default=18200)
    ap.add_argument("--root", required=True, help="素材根目录（/media/ 映射到这里）")
    ap.add_argument("--here", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--player", default="abr_player.html")
    ap.add_argument("--kbps", type=int, default=0, help="全局出口带宽，0 = 不限速")
    ap.add_argument("--kbps-plan", default="", help='带宽时间表，形如 "0:2500,12:600"（秒:千比特/秒）')
    ap.add_argument("--result", required=True)
    ap.add_argument("--reqlog", required=True)
    a = ap.parse_args()

    for p in (a.result, a.reqlog):
        if os.path.exists(p):
            os.remove(p)

    Handler.root = a.root
    Handler.here = a.here
    Handler.player_html = a.player
    Handler.result_path = a.result
    Handler.rate_limit_kbps = a.kbps
    plan = []
    for part in (a.kbps_plan or "").split(","):
        part = part.strip()
        if not part:
            continue
        ts, kb = part.split(":")
        plan.append((float(ts), float(kb)))
    Handler.rate = GlobalRate(a.kbps, plan) if (a.kbps > 0 or plan) else None
    Handler.log = Logger(a.reqlog, time.perf_counter())

    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print(f"serving host={a.host} port={a.port} root={a.root} kbps={a.kbps} plan={plan}", flush=True)
    try:
        srv.serve_forever()
    finally:
        Handler.log.close()


if __name__ == "__main__":
    main()
