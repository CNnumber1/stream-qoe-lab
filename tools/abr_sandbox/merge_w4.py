# -*- coding: utf-8 -*-
"""合并 W4 v2 数据集：稳态链路（L1/L2 沿用 v1 有效样本）+ 修复后重跑的 L3。

为什么只换 L3：L1/L2 是恒定链路，服务端带宽时间表从不缩小 cap，旧的
GlobalRate.take() 截断 bug 不会触发；L3 是唯一带降速的链路，旧批次 9/12 个
样本死在降速点之后，必须整段重跑。合并时按 link 白名单挑选，避免把被污染的
样本混进最终表。

用法：
    python tools/abr_sandbox/merge_w4.py --out experiments/w4_abr --tag w4v2_all
"""

import argparse
import csv
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE))

from src.abr.metrics import aggregate  # noqa: E402

KEEP_FROM_V1 = ("L1", "L2")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag", default="w4v2_all")
    ap.add_argument("--v1", default="w4v1_rows.json")
    ap.add_argument("--l3", default="w4v2_l3_rows.json")
    args = ap.parse_args()

    out = Path(args.out)
    v1 = json.load(open(out / args.v1, "r", encoding="utf-8"))
    l3 = json.load(open(out / args.l3, "r", encoding="utf-8"))

    kept = [r for r in v1 if r.get("link") in KEEP_FROM_V1]
    dropped = [r for r in v1 if r.get("link") not in KEEP_FROM_V1]
    rows = kept + l3
    rows.sort(key=lambda r: (r.get("link"), r.get("strategy"), r.get("rep")))

    (out / f"{args.tag}_rows.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    agg = aggregate(rows)
    (out / f"{args.tag}_agg.json").write_text(
        json.dumps(agg, ensure_ascii=False, indent=1), encoding="utf-8")

    cols = ["link", "strategy", "rep", "ok", "error", "abr_effective", "end_reason",
            "kbps_plan", "startup_render_ms", "stall_count", "stall_total_ms",
            "stall_max_ms", "stall_censored", "rebuffer_ratio",
            "avg_bitrate_kbps", "avg_bitrate_playing_kbps", "quality_changes",
            "download_kbps", "played_s", "video_frags"]
    with open(out / f"{args.tag}.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)

    print("[merge] kept from v1:", len(kept), "dropped(from v1, %s):" % (KEEP_FROM_V1,), len(dropped))
    print("[merge] l3 rerun:", len(l3), "total:", len(rows),
          "fails:", sum(1 for r in rows if not r.get("ok")))
    for r in agg:
        print("  %-3s %-11s n=%d start=%.0f stall=%.0f avg=%.0f playing=%.0f qchg=%.1f" % (
            r["link"], r["strategy"], r["n_ok"],
            r.get("startup_render_ms_mean") or -1, r.get("stall_total_ms_mean") or -1,
            r.get("avg_bitrate_kbps_mean") or -1,
            r.get("avg_bitrate_playing_kbps_mean") or -1,
            r.get("quality_changes_mean") or -1))


if __name__ == "__main__":
    main()
