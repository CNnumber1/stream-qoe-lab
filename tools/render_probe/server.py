"""最小渲染侧首帧（render-present）探针服务器：受限带宽点播 + 结果回收。

- 支持 Range（206），使 <video> 可以渐进播放
- --kbps>0 时按平均码率限速（分块发送 + 按已发送字节与时间戳校正 sleep）
- POST /report 回收页面内测得的时间戳
"""
import argparse
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

HERE = os.path.dirname(os.path.abspath(__file__))
RESULT = {"payload": None}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    root = HERE
    kbps = 0
    result_path = os.path.join(HERE, "result.json")

    def log_message(self, fmt, *args):
        pass

    # ---------- GET ----------
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            return self._html()
        if u.path.startswith("/media/"):
            return self._media(unquote(u.path[len("/media/"):]))
        self.send_error(404)

    def _html(self):
        body = open(os.path.join(HERE, "player.html"), "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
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
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        # 限速时按 50ms 时间片切片发送，避免"一个 32KB 块就装下整个首帧"使限速失效
        if self.kbps > 0:
            chunk = max(512, int(self.kbps * 1000 / 8 * 0.05))
            slice_s = 0.05
        else:
            chunk = 32 * 1024
            slice_s = 0.0
        sent = 0
        t0 = time.perf_counter()
        kbps = self.kbps
        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                n = min(chunk, remaining)
                buf = f.read(n)
                if not buf:
                    break
                try:
                    self.wfile.write(buf)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                sent += len(buf)
                remaining -= len(buf)
                if kbps > 0:
                    target = sent * 8.0 / (kbps * 1000.0)
                    lag = target - (time.perf_counter() - t0)
                    if lag > 0:
                        time.sleep(lag)

    # ---------- POST ----------
    def do_POST(self):
        if urlparse(self.path).path != "/report":
            return self.send_error(404)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {"error": "bad_json", "raw": raw.decode("utf-8", "replace")[:500]}
        RESULT["payload"] = payload
        with open(self.result_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1",
                    help="监听地址；链路整形实验时绑到 veth 侧地址，"
                         "让流量真正经过 veth 而不是回环")
    ap.add_argument("--port", type=int, default=18080)
    ap.add_argument("--root", default=HERE)
    ap.add_argument("--kbps", type=int, default=0, help="0 = 不限速")
    ap.add_argument("--result", default=os.path.join(HERE, "result.json"))
    a = ap.parse_args()
    Handler.root = a.root
    Handler.kbps = a.kbps
    Handler.result_path = a.result
    if os.path.exists(a.result):
        os.remove(a.result)
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print(f"serving host={a.host} port={a.port} root={a.root} kbps={a.kbps}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
