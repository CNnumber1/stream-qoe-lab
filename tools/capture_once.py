"""单次实验的同步抓包封装。

设计原则（按外部评审裁决）：
- 抓包用 Windows 内置 pktmon，分析用 Wireshark 的 tshark；
- 本脚本只做"编排 + 调用"，不解析 TCP 流、不解析 RTSP 消息，避免自研协议分析器。

用法：
    python tools/capture_once.py --profile normal --out reports/pcap/pcap01
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

PROJ = Path(__file__).resolve().parent.parent
PKTMON = Path(r"C:\Windows\system32\PktMon.exe")
TSHARK = Path(r"C:\Program Files\Wireshark\tshark.exe")
PORTS = [8554, 8555]


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=kw.pop("timeout", 120), **kw)


def stop_existing():
    run([str(PKTMON), "stop"])
    run([str(PKTMON), "filter", "remove"])


def add_filters():
    for p in PORTS:
        run([str(PKTMON), "filter", "add", f"p{p}", "-p", str(p), "-t", "tcp"])


def start_capture(etl_path):
    etl_path.parent.mkdir(parents=True, exist_ok=True)
    r = run([str(PKTMON), "start", "--capture", "--pkt-size", "0", "-f", str(etl_path)])
    if r.returncode != 0:
        raise RuntimeError(f"pktmon start 失败: {r.stdout}\n{r.stderr}")


def stop_capture():
    run([str(PKTMON), "stop"], timeout=180)


def to_pcapng(etl_path, pcapng_path):
    r = run([str(PKTMON), "pcapng", str(etl_path), "-o", str(pcapng_path)], timeout=300)
    return r.returncode == 0 and pcapng_path.exists()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="normal")
    ap.add_argument("--seconds", type=int, default=20)
    ap.add_argument("--batch", default="pcap01")
    ap.add_argument("--out", required=True, help="输出目录，存放 etl/pcapng/摘要")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    etl = out / f"{args.profile}.etl"
    pcapng = out / f"{args.profile}.pcapng"

    stop_existing()
    add_filters()

    # 先启动抓包，再启动实验，确保 TCP SYN 被捕获
    start_capture(etl)
    print(f"[capture] started -> {etl}")
    t_start = time.time()

    exp = run([sys.executable, "src/orchestrator/run_experiment.py",
               "--profile", args.profile, "--repeats", "1",
               "--seconds", str(args.seconds), "--batch", args.batch],
              cwd=str(PROJ), timeout=300)
    print("[experiment] rc =", exp.returncode)
    print(exp.stdout[-800:])

    time.sleep(1.0)  # 让尾包落盘
    stop_capture()
    print(f"[capture] stopped, elapsed {time.time() - t_start:.1f}s")

    ok = to_pcapng(etl, pcapng)
    summary = {
        "profile": args.profile,
        "etl": str(etl), "etl_bytes": etl.stat().st_size if etl.exists() else 0,
        "pcapng": str(pcapng), "pcapng_ok": ok,
        "experiment_rc": exp.returncode,
        "experiment_stdout_tail": exp.stdout[-1500:],
    }

    # 用 tshark 做最基本的可用性统计（只统计，不解析协议语义）
    if ok and TSHARK.exists():
        r = run([str(TSHARK), "-r", str(pcapng), "-q", "-z", "io,phs"], timeout=180)
        summary["tshark_phs"] = r.stdout[-2000:] if r.returncode == 0 else f"rc={r.returncode} {r.stderr[:300]}"
        r2 = run([str(TSHARK), "-r", str(pcapng), "-T", "fields", "-e", "tcp.srcport",
                  "-Y", "tcp"], timeout=180)
        if r2.returncode == 0:
            from collections import Counter
            c = Counter(x.strip() for x in r2.stdout.splitlines() if x.strip())
            summary["tcp_packets_by_srcport"] = dict(c.most_common(10))

    (out / f"{args.profile}.summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "experiment_stdout_tail"},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
