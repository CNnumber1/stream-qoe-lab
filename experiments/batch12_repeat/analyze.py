#!/usr/bin/env python3
"""batch12_repeat 统计：单因素重复档的分位统计 + 复合档离散度。

输入：本目录 raw/ 下 runner 原始逐样本 CSV（<stage>.csv，UTF-8-BOM，含 rep 列）。
输出：
  summary_single.csv    单因素（delay / loss）逐档 n / mean / std / P50 / P90 / P95 / max
  summary_compound.csv  复合档（rate+delay+loss）逐素材离散度

口径：
  - 只统计 ok=True 的行；失败行单独计数写进 n_fail 列，不参与分位。
  - 同一档位跨批次（10 次重复批 + 30 次重复批）合并统计，batch 列记录来源。
  - 重尾判定：ttff_render_ms > HEAVY_TAIL_MS，用于数「重尾发生次数」，不用来剔除样本。
"""

from __future__ import annotations

import argparse
import csv
import io
import os
import statistics as st

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, "raw")
HEAVY_TAIL_MS = 3000.0

# stage 名 -> (group, level, batch)
STAGE_MAP = {
    "s_delay_0": ("delay", "0ms", "r10"),
    "s_delay_20": ("delay", "20ms", "r10"),
    "s_delay_25": ("delay", "25ms", "r10"),
    "s_delay_30": ("delay", "30ms", "r10"),
    "s_delay_40": ("delay", "40ms", "r10"),
    "s_delay_50": ("delay", "50ms", "r10"),
    "s_delay_60": ("delay", "60ms", "r10"),
    "s_delay_80": ("delay", "80ms", "r10"),
    "s_delay_100": ("delay", "100ms", "r10"),
    "s_loss_1": ("loss", "1%", "r10"),
    "s_loss_2": ("loss", "2%", "r10"),
    "s_loss_5": ("loss", "5%", "r10"),
    "r30_loss_1": ("loss", "1%", "r30"),
    "r30_loss_3": ("loss", "3%", "r30"),
    "r30_loss_5": ("loss", "5%", "r30"),
    "r30_delay_20": ("delay", "20ms", "r30"),
}

COMPOUND_STAGES = {
    "c100_d40_l1": "100kbit+40ms+1%loss",
    "c100_d40_l1_long": "100kbit+40ms+1%loss",  # 同档放宽 timeout 的单素材补测，并入同一档
    "c150_d40_l1": "150kbit+40ms+1%loss",
    "c75_d40_l1": "75kbit+40ms+1%loss",
    # batch15：同一档位单独放宽播放器超时（25s→90s）的补测，并入同档
    "c75_long_9480": "75kbit+40ms+1%loss",
}

LEVEL_ORDER = ["0ms", "20ms", "25ms", "30ms", "40ms", "50ms", "60ms", "80ms", "100ms",
               "1%", "2%", "3%", "5%"]


def pct(values: list[float], p: float) -> float:
    """线性插值分位数（n 小时比 nearest-rank 稳定）。"""
    v = sorted(values)
    if not v:
        raise ValueError("empty")
    if len(v) == 1:
        return v[0]
    k = (len(v) - 1) * p
    f = int(k)
    c = min(f + 1, len(v) - 1)
    return v[f] + (v[c] - v[f]) * (k - f)


def load_stage(path: str) -> list[dict]:
    with io.open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def collect_single(raw_dirs: list[str] | None = None) -> dict[tuple[str, str], dict]:
    dirs = raw_dirs or [RAW]
    buckets: dict[tuple[str, str], dict] = {}
    for stage, (group, level, batch) in STAGE_MAP.items():
        for raw in dirs:
            path = os.path.join(raw, f"{stage}.csv")
            if not os.path.exists(path):
                continue
            for row in load_stage(path):
                key = (group, level)
                b = buckets.setdefault(
                    key, {"vals": [], "fail": 0, "batches": set(), "media": set()}
                )
                b["media"].add(row["media"])
                if row["ok"] != "True" or not row["ttff_render_ms"]:
                    b["fail"] += 1
                    continue
                b["vals"].append(float(row["ttff_render_ms"]))
                b["batches"].add(batch)
    return buckets


def build_single_rows(buckets: dict) -> list[dict]:
    base = buckets.get(("delay", "0ms"))
    base_mean = st.mean(base["vals"]) if base and base["vals"] else None
    base_p95 = pct(base["vals"], 0.95) if base and base["vals"] else None
    rows = []
    for (group, level), b in sorted(
        buckets.items(),
        key=lambda kv: (kv[0][0] != "delay", LEVEL_ORDER.index(kv[0][1])),
    ):
        v = b["vals"]
        if not v:
            continue
        mean = st.mean(v)
        rows.append(
            {
                "group": group,
                "level": level,
                "media": ";".join(sorted(b["media"])),
                "batches": "+".join(sorted(b["batches"])),
                "n": len(v),
                "n_fail": b["fail"],
                "mean_ms": round(mean, 1),
                "std_ms": round(st.pstdev(v), 1),
                "min_ms": round(min(v), 1),
                "p50_ms": round(pct(v, 0.50), 1),
                "p90_ms": round(pct(v, 0.90), 1),
                "p95_ms": round(pct(v, 0.95), 1),
                "max_ms": round(max(v), 1),
                "delta_mean_ms": round(mean - base_mean, 1) if base_mean else "",
                "delta_mean_pct": round((mean / base_mean - 1) * 100, 1) if base_mean else "",
                "delta_p95_ms": round(pct(v, 0.95) - base_p95, 1) if base_p95 else "",
                "heavy_tail": sum(1 for x in v if x > HEAVY_TAIL_MS),
            }
        )
    return rows


def collect_compound(raw_dirs: list[str] | None = None) -> list[dict]:
    dirs = raw_dirs or [RAW]
    rows = []
    tiers: dict[str, dict[str, list[float]]] = {}
    stages_seen: dict[str, dict[str, set[str]]] = {}
    for stage, tier in COMPOUND_STAGES.items():
        for raw in dirs:
            path = os.path.join(raw, f"{stage}.csv")
            if not os.path.exists(path):
                continue
            for row in load_stage(path):
                stages_seen.setdefault(tier, {}).setdefault(row["media"], set()).add(stage)
                if row["ok"] != "True" or not row["ttff_render_ms"]:
                    continue
                tiers.setdefault(tier, {}).setdefault(row["media"], []).append(
                    float(row["ttff_render_ms"])
                )
    for tier, per_media in tiers.items():
        for media, v in per_media.items():
            rows.append(
                {
                    "tier": tier,
                    "media": media,
                    "stages": "+".join(sorted(stages_seen.get(tier, {}).get(media, set()))),
                    "n": len(v),
                    "mean_ms": round(st.mean(v), 1),
                    "min_ms": round(min(v), 1),
                    "max_ms": round(max(v), 1),
                    "spread_ms": round(max(v) - min(v), 1),
                    "p50_ms": round(pct(v, 0.50), 1),
                    "p90_ms": round(pct(v, 0.90), 1),
                }
            )
    return rows


def write_csv(path: str, rows: list[dict]) -> None:
    if not rows:
        return
    with io.open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="batch12/batch13 单因素与复合档统计")
    ap.add_argument("--raw", action="append", default=None,
                    help="raw CSV 所在目录，可多次指定；默认本目录 raw/")
    ap.add_argument("--out", default=None, help="summary CSV 输出目录，默认本目录")
    args = ap.parse_args(argv)
    raw_dirs = args.raw or [RAW]
    out = args.out or HERE

    buckets = collect_single(raw_dirs)
    single = build_single_rows(buckets)
    compound = collect_compound(raw_dirs)
    write_csv(os.path.join(out, "summary_single.csv"), single)
    write_csv(os.path.join(out, "summary_compound.csv"), compound)

    hdr = f"{'group':6} {'level':6} {'n':>3} {'fail':>4} {'mean':>8} {'std':>6} {'P50':>8} {'P90':>8} {'P95':>8} {'max':>8} {'d_mean':>8} {'d_p95':>7} {'tail':>4}"
    print(hdr)
    for r in single:
        print(
            f"{r['group']:6} {r['level']:6} {r['n']:3d} {r['n_fail']:4d} {r['mean_ms']:8.1f} "
            f"{r['std_ms']:6.1f} {r['p50_ms']:8.1f} {r['p90_ms']:8.1f} {r['p95_ms']:8.1f} "
            f"{r['max_ms']:8.1f} {r['delta_mean_ms']:8.1f} {r['delta_p95_ms']:7.1f} {r['heavy_tail']:4d}"
        )
    print()
    for r in compound:
        print(
            f"{r['tier']:24} {r['media']:32} n={r['n']} mean={r['mean_ms']:8.1f} "
            f"min={r['min_ms']:8.1f} max={r['max_ms']:8.1f} spread={r['spread_ms']:8.1f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
