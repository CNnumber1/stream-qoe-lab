# -*- coding: utf-8 -*-
"""ABR 沙盒批量驱动（W4）。

一次实验 = （链路配置 × ABR 策略 × 重复次数）串行执行：
    netem 施加时延 → 起受限带宽 DASH server → netns 内起无头 Chrome 播放 → 收页面上报

为什么必须串行：本机 3GB 内存的单机实验台上，两个 Chrome 并发会互相抢 CPU 与
内存，链路条件也不再是配置里的那条（历史批次已因并发把样本打成 page_timeout）。
所以本驱动明确单实例、逐样本执行，失败样本保留原始日志、不静默剔除。

用法（远端 VM）：
    python tools/abr_sandbox/abr_runner.py \
      --root /home/ubuntu/StreamQoELab/media \
      --out experiments/w4_abr \
      --tag w4_pilot --reps 1 --window 20000 \
      --links '[{"name":"L1","kbps":2500,"delay_ms":20}]' \
      --strategies throughput bola dynamic
"""

import argparse
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]
sys.path.insert(0, str(BASE))

from src.abr.metrics import summarize, aggregate  # noqa: E402

CHROME_CANDIDATES = ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"]
SUDO_PWD = os.environ.get("SUDO_PWD", "123456")


MPD_NS = "{urn:mpeg:dash:schema:mpd:2011}"


def parse_mpd_video_ids(mpd_path):
    """从 MPD 里取出视频 AdaptationSet 下所有 Representation 的 id。

    用途：服务端请求日志里只有 streamN 这类路径，而 streamN 的 N 是
    Representation id（ffmpeg 为每档视频各编一个编号），不等于「视频/音频」之分。
    把它交给 metrics.download_stats 才能正确聚合视频吞吐。
    """
    try:
        tree = ET.parse(mpd_path)
    except Exception:
        return None
    ids = []
    for aset in tree.iter(MPD_NS + "AdaptationSet"):
        ctype = aset.get("contentType") or ""
        if ctype and ctype != "video":
            continue
        for rep in aset.findall(MPD_NS + "Representation"):
            rid = rep.get("id")
            if rid is not None and rid.isdigit():
                ids.append(int(rid))
    return ids or None

def resolve_chrome(explicit=None):
    if explicit:
        return explicit
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("找不到 Chrome/Chromium，请用 --chrome 指定")


def sudo(cmd, timeout=60):
    """以 root 执行一条命令（用 -S 传密码，避免交互）。"""
    full = f"echo {shlex.quote(SUDO_PWD)} | sudo -S -p '' bash -lc {shlex.quote(cmd)}"
    return subprocess.run(["bash", "-c", full], capture_output=True, text=True, timeout=timeout)


def netem_up(netem_sh):
    r = sudo(f"bash {netem_sh} up")
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def netem_apply(netem_sh, delay_ms, jitter_ms=0, loss_pct=0.0):
    parts = [f"delay {int(delay_ms)}ms"]
    if jitter_ms:
        parts.append(f"{int(jitter_ms)}ms distribution normal")
    if loss_pct:
        parts.append(f"loss {loss_pct}%")
    params = " ".join(parts)
    r = sudo(f"bash {netem_sh} apply '{params}'")
    return r.returncode == 0, params, (r.stdout + r.stderr).strip()


def wait_port(host, port, timeout=15.0):
    import socket
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.15)
    return False


def kill_group(proc):
    if proc is None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
    except Exception:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass


def kill_by_profile(profile):
    subprocess.run(["pkill", "-f", str(profile)], capture_output=True)


def run_sample(args, chrome, link, strategy, rep, port, outdir):
    tag = f"{link['name']}_{strategy}_r{rep}"
    result = outdir / f"{tag}.report.json"
    reqlog = outdir / f"{tag}.requests.jsonl"
    for p in (result, reqlog):
        if p.exists():
            p.unlink()

    ok_link, detail, msg = netem_apply(args.netem_script, link["delay_ms"],
                                       link.get("jitter_ms", 0), link.get("loss_pct", 0.0))
    if not ok_link:
        return {"link": link["name"], "strategy": strategy, "rep": rep,
                "ok": False, "error": "netem_apply_failed:" + detail[:200]}, None

    profile = outdir / "_profiles" / f"p{port}_{uuid.uuid4().hex[:8]}"
    profile.parent.mkdir(parents=True, exist_ok=True)

    # 带宽时间表：恒定链路等价于 [(0, kbps)]，阶跃链路按 timeline 逐段切换
    timeline = link.get("timeline") or [{"t_s": 0, "kbps": link["kbps"]}]
    plan = ",".join(f"{seg['t_s']}:{seg['kbps']}" for seg in timeline)
    srv = subprocess.Popen(
        [sys.executable, str(HERE / "abr_server.py"),
         "--host", args.host, "--port", str(port),
         "--root", str(args.root), "--kbps", str(timeline[0]["kbps"]),
         "--kbps-plan", plan,
         "--result", str(result), "--reqlog", str(reqlog)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    chrome_proc = None
    report = {}
    try:
        if not wait_port(args.host, port):
            return {"link": link["name"], "strategy": strategy, "rep": rep,
                    "ok": False, "error": "server_port_timeout"}, None

        url = (f"http://{args.host}:{port}/?src={args.mpd}&abr={strategy}"
               f"&window={args.window}&label={tag}")
        chrome_args = [
            chrome, "--headless=new", "--no-sandbox", "--use-angle=swiftshader",
            "--autoplay-policy=no-user-gesture-required", "--mute-audio",
            "--no-first-run", "--disable-extensions", "--disable-sync",
            "--disable-background-networking", "--disable-component-update",
            "--disable-default-apps", "--no-default-browser-check",
            "--disable-dev-shm-usage",
            f"--user-data-dir={profile}", url,
        ]
        # netns 内起浏览器需要 root；因此整条命令经 sudo 执行，
        # Chrome 自身在 root 下必须 --no-sandbox（仅限本隔离虚拟机）。
        inner = " ".join(shlex.quote(a) for a in chrome_args)
        cmd = f"echo {shlex.quote(SUDO_PWD)} | sudo -S -p '' ip netns exec {args.netns} {inner}"
        chrome_proc = subprocess.Popen(
            ["bash", "-c", cmd],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=os.setsid,
        )

        end = time.time() + args.window / 1000.0 + args.grace
        while time.time() < end:
            if result.exists():
                time.sleep(0.2)
                try:
                    report = json.loads(result.read_text(encoding="utf-8"))
                    break
                except json.JSONDecodeError:
                    pass
            time.sleep(0.2)
        if not report:
            return {"link": link["name"], "strategy": strategy, "rep": rep,
                    "ok": False, "error": "page_timeout"}, None
    finally:
        if chrome_proc is not None:
            kill_group(chrome_proc)
            kill_by_profile(profile)
        try:
            srv.terminate()
            srv.wait(timeout=5)
        except Exception:
            srv.kill()
        time.sleep(0.3)
        if profile.exists():
            shutil.rmtree(profile, ignore_errors=True)

    reqs = []
    if reqlog.exists():
        for line in reqlog.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    reqs.append(json.loads(line))
                except json.JSONDecodeError:
                    pass

    row = summarize(report, reqs, video_ids=args.video_ids)
    row.update({
        "link": link["name"],
        "kbps_limit": link["kbps"],
        "kbps_plan": plan,
        "delay_ms": link["delay_ms"],
        "netem_params": detail,
        "rep": rep,
        "window_ms": args.window,
    })
    (outdir / f"{tag}.summary.json").write_text(
        json.dumps({"row": row, "report": report, "requests": reqs},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    return row, report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, help="server 素材根，/media/ 映射到这里")
    ap.add_argument("--mpd", default="/media/abr/manifest.mpd")
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag", default="w4_abr")
    ap.add_argument("--links", required=True, help="JSON 数组：[{name,kbps,delay_ms,jitter_ms?,loss_pct?}]")
    ap.add_argument("--strategies", nargs="+", default=["throughput", "bola", "dynamic"])
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--window", type=int, default=30000, help="页面观测窗口（毫秒）")
    ap.add_argument("--grace", type=float, default=45.0, help="页面超时后的额外等待（秒）")
    ap.add_argument("--port-start", type=int, default=18300)
    ap.add_argument("--host", default="10.9.0.1")
    ap.add_argument("--netns", default="qoe")
    ap.add_argument("--netem-script", default="/home/ubuntu/netem_lab.sh")
    ap.add_argument("--chrome", default=None)
    a = ap.parse_args()

    chrome = resolve_chrome(a.chrome)
    links = json.loads(a.links)
    outdir = Path(a.out)
    (outdir / "samples").mkdir(parents=True, exist_ok=True)

    # MPD 的磁盘路径：--root + --mpd（--mpd 是 URL 路径，形如 /media/abr/manifest.mpd）
    mpd_rel = a.mpd.split("/media/", 1)[-1]
    mpd_disk = Path(a.root) / mpd_rel
    a.video_ids = parse_mpd_video_ids(mpd_disk)
    print(f"[mpd] {mpd_disk} video_reps={a.video_ids}", flush=True)

    ok, msg = netem_up(a.netem_script)
    print(f"[netem] up ok={ok} {msg}", flush=True)
    if not ok:
        raise SystemExit("netns 建立失败，终止")

    rows = []
    port = a.port_start
    total = len(links) * len(a.strategies) * a.reps
    n = 0
    for link in links:
        for strategy in a.strategies:
            for rep in range(1, a.reps + 1):
                n += 1
                port += 1
                t = time.time()
                print(f"[{n}/{total}] link={link['name']} {link['kbps']}kbps "
                      f"{link['delay_ms']}ms strategy={strategy} rep={rep}", flush=True)
                try:
                    row, _ = run_sample(a, chrome, link, strategy, rep, port, outdir / "samples")
                except Exception as e:  # 单样本异常不得打断整批
                    row = {"link": link["name"], "strategy": strategy, "rep": rep,
                           "ok": False, "error": f"exception:{type(e).__name__}:{e}"}
                row["elapsed_s"] = round(time.time() - t, 1)
                rows.append(row)
                print(f"    -> ok={row.get('ok')} abr={row.get('abr_effective')} "
                      f"err={row.get('error') or '-'} "
                      f"start_render={row.get('startup_render_ms')} "
                      f"stalls={row.get('stall_count')} stall_ms={row.get('stall_total_ms')} "
                      f"avg_kbps={row.get('avg_bitrate_kbps')} "
                      f"dl_kbps={row.get('download_kbps')} t={row['elapsed_s']}s", flush=True)

    # netem 复位，别把整形留在链路上
    sudo(f"bash {a.netem_script} clear")

    (outdir / f"{a.tag}_rows.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    agg = aggregate(rows)
    (outdir / f"{a.tag}_agg.json").write_text(
        json.dumps(agg, ensure_ascii=False, indent=1), encoding="utf-8")

    cols = ["link", "strategy", "rep", "ok", "error", "startup_render_ms", "startup_playback_ms",
            "stall_count", "stall_total_ms", "stall_max_ms", "rebuffer_ratio",
            "avg_bitrate_kbps", "quality_changes", "download_kbps", "mean_frag_download_ms",
            "video_frags", "kbps_limit", "delay_ms", "measured_ms", "elapsed_s"]
    csv_path = outdir / f"{a.tag}.csv"
    import csv as _csv
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = _csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"\nCSV: {csv_path}")
    print(f"AGG: {outdir / (a.tag + '_agg.json')}")


if __name__ == "__main__":
    main()
