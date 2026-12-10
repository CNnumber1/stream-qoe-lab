"""TTFF 渲染侧探针 runner：按「素材 x 限速档 x 重复次数」批量驱动无头浏览器。

## 测量口径（写死，便于复核）

以页面在浏览器就绪后设置 `video.src` 并调用 `play()` 的时刻为 t0（"播放请求"）：

- `ttff_render_ms`     = 首帧 `requestVideoFrameCallback` 回调 - t0
                        首帧进入呈现管线（合成器已接收该帧）的墙钟时刻
- `ttff_compositor_ms` = `meta.expectedDisplayTime` - t0
                        合成器预计上屏时刻，不含显示器刷新相位
- `decode_ready_ms`    = `loadeddata` - t0
                        解码侧首帧就绪，**不是**呈现侧指标，缺失时为空
- `playing_ms`         = `playing` - t0

以上三项均为「进程内 / 容器内渲染侧」测量，**不等价于显示器物理出光**，
也不等价于真实用户设备上的 TTFF。对外只能称「容器化无头客户端呈现 TTFF」。

## 为什么不把 decode_ready 当 TTFF

低码率档下 `loadeddata` 常常完全不触发（首帧解码完成早于该事件轮询），
用解码侧事件替代呈现侧会系统性低估起播延迟，见 docs/FINDINGS_v0.7.md 第 3 节。

## 首关键帧字节数

每个素材额外用 ffprobe 记录首个关键帧（I 帧）尺寸与文件总字节数。
v0.7 的实测结论是：**起播延迟主要由「起播所需字节数」决定，而后者与首关键帧大小强相关**，
与平均码率只有弱相关。因此该列不是装饰信息，是解释 TTFF 差异的主变量。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

DEFAULT_CHROME_CANDIDATES = [
    os.environ.get("RENDER_PROBE_CHROME", ""),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
]


def resolve_chrome(explicit: str | None) -> str:
    for c in ([explicit] if explicit else []) + DEFAULT_CHROME_CANDIDATES:
        if c and os.path.isfile(c):
            return c
    raise SystemExit(
        "找不到 Chrome/Chromium，可显式传 --chrome，或设置环境变量 RENDER_PROBE_CHROME"
    )


def probe_first_keyframe(ffprobe: str | None, path: Path) -> tuple[int | None, int]:
    """返回 (首关键帧字节数, 文件字节数)。ffprobe 不可用时首帧为 None。"""
    size = path.stat().st_size
    if not ffprobe or not os.path.isfile(ffprobe):
        return None, size
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "packet=size,flags", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=120,
        ).stdout
    except Exception:
        return None, size
    for line in out.splitlines():
        parts = line.split(",")
        if len(parts) >= 2 and "K" in parts[1]:
            try:
                return int(parts[0]), size
            except ValueError:
                break
    return None, size


def wait_port(port: int, timeout: float = 15.0, host: str = "127.0.0.1") -> bool:
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            s.settimeout(0.3)
            if s.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.1)
    return False


def kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(os.getpgid(pid), 9)
        except Exception:
            pass


def kill_by_profile(profile) -> int:
    """按 --user-data-dir 兜底清理 headless Chrome。

    Windows 上 `chrome.exe` 首个进程常作为 launcher 快速退出（拉起真实浏览器进程
    后自身结束），此时 chrome_proc.pid 已死、进程树断开，`taskkill /T /PID` 杀不到
    真正的浏览器与渲染进程，长时间批量跑会累积成百上千个孤儿进程，拖慢整机并让
    后续样本超时。这里按 profile 目录（每个样本唯一）二次精确清理。
    """
    if os.name != "nt":
        return 0
    ps = (
        "$p='" + str(profile) + "';"
        "$n=0;"
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "Where-Object { $_.CommandLine -like ('*' + $p + '*') -and "
        "$_.CommandLine -notlike '*--type=*' } | "
        "ForEach-Object { taskkill /F /T /PID $_.ProcessId 2>$null | Out-Null; $n++ };"
        "Write-Output $n"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        return int(out.splitlines()[-1]) if out else 0
    except Exception:
        return 0


def purge_profile(profile) -> int:
    """删掉本样本的 Chrome profile 目录，返回释放的字节数。

    每个 profile 实测约 16MB（80k 个文件 / 430 个 profile ≈ 6.8GB），
    batch10 跑完直接把实验盘吃满。结果已由 `/report` 落盘到 `raw_*.json`，
    profile 只是浏览器运行时状态，删掉不影响任何结论；失败静默，
    不因清理问题判样本失败。
    """
    p = Path(profile)
    if not p.exists():
        return 0
    freed = 0
    try:
        freed = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
    except OSError:
        pass
    try:
        shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass
    return freed


def run_once(py, server_py, root, media, kbps, port, result, profile,
             chrome, timeout=30, netem=None, keep_profile=False,
             host="127.0.0.1", chrome_wrap=None, player_timeout=None):
    if result.exists():
        result.unlink()
    srv = subprocess.Popen(
        [py, str(server_py), "--host", host, "--port", str(port),
         "--root", str(root), "--kbps", str(kbps), "--result", str(result)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    chrome_proc = None
    try:
        if not wait_port(port, host=host):
            return {"ok": False, "error": "server_port_timeout"}
        url = f"http://{host}:{port}/?src=/media/{media}"
        if netem:
            url += f"&netem={netem}"
        if player_timeout:
            url += f"&ptimeout={int(player_timeout)}"
        chrome_args = [chrome, "--headless=new", "--use-angle=swiftshader",
                       "--autoplay-policy=no-user-gesture-required", "--mute-audio",
                       "--no-first-run", "--disable-extensions", "--disable-sync",
                       "--disable-background-networking", "--disable-component-update",
                       "--disable-default-apps", "--no-default-browser-check",
                       f"--user-data-dir={profile}", url]
        # 链路整形实验需要 Chrome 进独立 netns（ip netns exec 要求 root），
        # root 下 Chrome 自身拒绝启动，必须显式关沙箱；仅限隔离虚拟机内使用。
        if (os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0):
            chrome_args.insert(1, "--no-sandbox")
        if chrome_wrap:
            chrome_args = shlex.split(chrome_wrap) + chrome_args
        chrome_proc = subprocess.Popen(
            chrome_args,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=(None if os.name == "nt" else os.setsid),
        )
        end = time.time() + timeout
        while time.time() < end:
            if result.exists():
                time.sleep(0.15)
                try:
                    return json.loads(result.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    pass
            time.sleep(0.15)
        return {"ok": False, "error": "page_timeout"}
    finally:
        if chrome_proc is not None:
            kill_tree(chrome_proc.pid)
            kill_by_profile(profile)
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except Exception:
            srv.kill()
        time.sleep(0.3)
        if not keep_profile:
            purge_profile(profile)


COLUMNS = [
    "media", "kbps_limit", "rep", "ok", "error",
    "ttff_render_ms", "ttff_compositor_ms", "decode_ready_ms", "playing_ms",
    "first_kf_bytes", "media_bytes", "netem",
    "presentedFrames", "nav_to_click_ms",
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--py", default=sys.executable)
    ap.add_argument("--server", default=str(Path(__file__).with_name("server.py")))
    ap.add_argument("--root", required=True, help="素材根目录")
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--media", nargs="+", required=True)
    ap.add_argument("--kbps", nargs="+", type=int, default=[0, 1000])
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--tag", default="batch09_ttff")
    ap.add_argument("--port-start", type=int, default=18100)
    ap.add_argument("--chrome", default=None)
    ap.add_argument("--ffprobe", default=os.environ.get("RENDER_PROBE_FFPROBE"))
    ap.add_argument("--netem", default="", help="注入到页面 URL 的环境标注，如 netem:100kbps,20ms")
    ap.add_argument("--host", default="127.0.0.1",
                    help="server 监听/页面访问地址；链路整形实验指向 veth 侧地址，"
                         "如 10.9.0.1，让流量真正过 veth 而不是回环")
    ap.add_argument("--chrome-wrap", default=None,
                    help="包在 Chrome 启动命令前的包装命令，如 "
                         "\"ip netns exec qoe\"，用于把浏览器放进独立 netns")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--player-timeout", type=float, default=None,
                    help="播放器级硬超时（毫秒，默认页面内置 25000）；测超长 TTFF 时放宽")
    ap.add_argument("--keep-profiles", action="store_true",
                    help="保留每样本的 Chrome profile 目录（默认跑完即删，一批约 6~7GB）")
    a = ap.parse_args()

    chrome = resolve_chrome(a.chrome)
    root = Path(a.root)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    prof_parent = out / "_profiles"
    prof_parent.mkdir(exist_ok=True)

    kf_cache: dict[str, tuple[int | None, int]] = {}
    rows = []
    port = a.port_start
    n = 0
    for media in a.media:
        if media not in kf_cache:
            kf_cache[media] = probe_first_keyframe(a.ffprobe, root / media)
        kf, nbytes = kf_cache[media]
        for kbps in a.kbps:
            for rep in range(1, a.reps + 1):
                n += 1
                port += 1
                profile = prof_parent / f"p{port}_{uuid.uuid4().hex[:8]}"
                result = out / f"raw_{port}.json"
                r = run_once(a.py, Path(a.server), root, media, kbps, port,
                             result, profile, chrome, a.timeout, a.netem,
                             a.keep_profiles, a.host, a.chrome_wrap, a.player_timeout)
                d = r.get("derived") or {}
                rows.append({
                    "media": media,
                    "kbps_limit": kbps,
                    "rep": rep,
                    "ok": r.get("ok"),
                    "error": r.get("error") or "",
                    "ttff_render_ms": d.get("ttff_render_ms"),
                    "ttff_compositor_ms": d.get("ttff_compositor_ms"),
                    "decode_ready_ms": d.get("decode_ready_ms"),
                    "playing_ms": d.get("playing_ms"),
                    "first_kf_bytes": kf,
                    "media_bytes": nbytes,
                    "netem": a.netem,
                    "presentedFrames": (r.get("rvfc") or {}).get("presentedFrames"),
                    "nav_to_click_ms": d.get("nav_to_click_ms"),
                })
                print(f"[{n}] {media} limit={kbps}k rep={rep} -> "
                      f"render={d.get('ttff_render_ms')} "
                      f"comp={d.get('ttff_compositor_ms')} "
                      f"decode={d.get('decode_ready_ms')} "
                      f"kf={kf} ok={r.get('ok')} err={r.get('error')}", flush=True)

    csv_path = out / f"{a.tag}.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    print(f"\nCSV: {csv_path}")

    # 空壳 profile 目录本身也收掉，避免 raw/ 里留一个空 _profiles/
    try:
        if prof_parent.exists() and not any(prof_parent.iterdir()):
            prof_parent.rmdir()
    except OSError:
        pass


if __name__ == "__main__":
    main()
