#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""batch17：把已跑完的 delay 单因素数据换算成「导航 → 首帧」端到端口径。

动机（来自 batch16 抓包）：`ttff_render_ms` 以播放器 `t0`（点击等价时刻）为起点，
**不含页面导航与页面加载**。抓包显示 100 ms 单向下行延迟下 `nav→t0` 另增 283 ms，
所以只报 TTFF 会低估用户真实首屏等待。

本脚本不跑新实验，只复用 batch12/13/14 的 raw JSON（`derived.ttff_render_ms` 与
`derived.nav_to_click_ms` 两个字段一直都在），输出三样东西：

1. `e2e_curve.csv`：每个 delay 档的 n / ok / TTFF / nav→t0 / 端到端 的 mean、P50、P90、σ；
2. `fit_e2e.csv`：≥30 ms 段对 TTFF 与端到端分别做最小二乘，给出斜率、截距、R²；
3. stdout 摘要。

端到端定义：`e2e = nav_to_click_ms + ttff_render_ms`，即「导航开始 → 首帧呈现」。
它与 TTFF 同源同一次运行，不是两次测量相加。

**口径审计（batch17 第二轮新增）**：`tools/render_probe/player.html` 在赋 `t0` 之前显式
`setTimeout(..., 300)`（约第 70~76 行，注释为「避免把 Chrome 冷启动开销算进 TTFF」），
而这 300 ms **落在 `nav_to_click_ms` 里**。它不是网络成本、不是页面加载成本，是探针自己注入的
固定静默。所以本脚本同时给出扣除版：

    e2e_net_ms = nav_to_click_ms + ttff_render_ms - PLAYER_SILENCE_MS

`PLAYER_SILENCE_MS` 默认 300，用 `--silence-ms` 可改；改 player.html 的常量时必须同步改这里。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from typing import Dict, List, Optional, Tuple

# stage 名 -> 单向下行 delay（ms）。只列 delay 单因素 stage，复合档与 loss 档不参与。
DELAY_STAGES: Dict[str, Tuple[str, int]] = {
    # stage: (batch_dir, delay_ms)
    "s_delay_0": ("batch12_repeat", 0),
    "s_delay_20": ("batch12_repeat", 20),
    "r30_delay_20": ("batch12_repeat", 20),
    "s_delay_25": ("batch14_knee_b75", 25),
    "s_delay_30": ("batch13_delay_fine", 30),
    "s_delay_40": ("batch13_delay_fine", 40),
    "s_delay_50": ("batch12_repeat", 50),
    "s_delay_60": ("batch13_delay_fine", 60),
    "s_delay_80": ("batch13_delay_fine", 80),
    "s_delay_100": ("batch12_repeat", 100),
}

FIELDS = ["ttff_render_ms", "nav_to_click_ms", "e2e_ms", "e2e_net_ms"]

# player.html 在 t0 之前注入的固定静默（ms）；与页面加载、网络均无关。
PLAYER_SILENCE_MS = 300.0


def pct(values: List[float], q: float) -> float:
    """线性插值分位（与 batch12 analyze 口径一致）。"""
    if not values:
        return float("nan")
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    frac = pos - lo
    return xs[lo] * (1 - frac) + xs[hi] * frac


def mean(values: List[float]) -> float:
    return sum(values) / len(values) if values else float("nan")


def stdev(values: List[float]) -> float:
    if len(values) < 2:
        return float("nan")
    m = mean(values)
    return (sum((v - m) ** 2 for v in values) / (len(values) - 1)) ** 0.5


SILENCE = [PLAYER_SILENCE_MS]


def load_stage(repo: str, batch_dir: str, stage: str) -> Dict[str, List[float]]:
    """读一个 stage 的全部 raw JSON，返回 ok 样本的四项指标。"""
    out: Dict[str, List[float]] = {k: [] for k in FIELDS}
    json_dir = os.path.join(repo, "experiments", batch_dir, "raw", "json", stage)
    if not os.path.isdir(json_dir):
        return out
    for name in sorted(os.listdir(json_dir)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(json_dir, name), encoding="utf-8") as fh:
            doc = json.load(fh)
        if not doc.get("ok"):
            continue
        derived = doc.get("derived") or {}
        ttff = derived.get("ttff_render_ms")
        nav = derived.get("nav_to_click_ms")
        if ttff is None or nav is None:
            continue
        out["ttff_render_ms"].append(float(ttff))
        out["nav_to_click_ms"].append(float(nav))
        out["e2e_ms"].append(float(nav) + float(ttff))
        out["e2e_net_ms"].append(float(nav) + float(ttff) - SILENCE[0])
    return out


def fit_least_squares(xs: List[float], ys: List[float]) -> Dict[str, float]:
    """返回 slope / intercept / r2。点数 < 2 或 x 无方差时返回 nan。"""
    n = len(xs)
    if n < 2:
        return {"n": n, "slope": float("nan"), "intercept": float("nan"), "r2": float("nan")}
    mx, my = mean(xs), mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return {"n": n, "slope": float("nan"), "intercept": float("nan"), "r2": float("nan")}
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else float("nan")
    return {"n": n, "slope": slope, "intercept": intercept, "r2": r2}


def build(repo: str) -> Tuple[List[dict], List[dict]]:
    curve: List[dict] = []
    for stage, (batch_dir, delay) in DELAY_STAGES.items():
        data = load_stage(repo, batch_dir, stage)
        if not any(data.values()):
            continue
        row = {
            "stage": stage,
            "batch": batch_dir,
            "delay_ms": delay,
            "n": len(data["e2e_ms"]),
        }
        for field in FIELDS:
            vals = data[field]
            row[f"{field}_mean"] = mean(vals)
            row[f"{field}_p50"] = pct(vals, 0.50)
            row[f"{field}_p90"] = pct(vals, 0.90)
            row[f"{field}_sd"] = stdev(vals)
        curve.append(row)
    curve.sort(key=lambda r: (r["delay_ms"], r["batch"]))

    # 拟合点：同一 delay 若出现两次（s_delay_20 与 r30_delay_20），按 n 加权合并均值
    agg: Dict[int, Dict[str, float]] = {}
    for row in curve:
        d = row["delay_ms"]
        slot = agg.setdefault(d, {"n": 0, "ttff": 0.0, "e2e": 0.0, "nav": 0.0, "e2e_net": 0.0})
        slot["n"] += row["n"]
        for key, field in (("ttff", "ttff_render_ms_mean"), ("e2e", "e2e_ms_mean"),
                           ("nav", "nav_to_click_ms_mean"), ("e2e_net", "e2e_net_ms_mean")):
            slot[key] += row[field] * row["n"]
    for slot in agg.values():
        if slot["n"]:
            for key in ("ttff", "e2e", "nav", "e2e_net"):
                slot[key] /= slot["n"]

    fits: List[dict] = []
    for label, subset in (("knee_ge30", [d for d in agg if d >= 30]), ("all", list(agg))):
        xs = [float(d) for d in sorted(subset)]
        for metric in ("ttff", "nav", "e2e", "e2e_net"):
            ys = [agg[d][metric] for d in sorted(subset)]
            res = fit_least_squares(xs, ys)
            fits.append({"segment": label, "metric": metric, **res})
    return curve, fits


def main(default_repo: Optional[str] = None) -> int:
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap = argparse.ArgumentParser(description="delay 单因素数据的端到端口径换算")
    ap.add_argument("--repo", default=default_repo or repo)
    ap.add_argument("--out", default=None, help="输出目录，默认本批次目录")
    ap.add_argument("--silence-ms", type=float, default=PLAYER_SILENCE_MS,
                    help="player.html 在 t0 之前注入的固定静默（默认 300）")
    args = ap.parse_args()

    SILENCE[0] = args.silence_ms
    out_dir = args.out or os.path.join(args.repo, "experiments", "batch17_endtoend")
    os.makedirs(out_dir, exist_ok=True)

    curve, fits = build(args.repo)
    if not curve:
        print("no delay stages found under", args.repo)
        return 1

    curve_path = os.path.join(out_dir, "e2e_curve.csv")
    with open(curve_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(curve[0].keys()))
        writer.writeheader()
        writer.writerows(curve)

    fit_path = os.path.join(out_dir, "fit_e2e.csv")
    with open(fit_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["segment", "metric", "n", "slope", "intercept", "r2"])
        writer.writeheader()
        for row in fits:
            writer.writerow({
                "segment": row["segment"],
                "metric": row["metric"],
                "n": row["n"],
                "slope": f"{row['slope']:.4f}" if row["slope"] == row["slope"] else "nan",
                "intercept": f"{row['intercept']:.1f}" if row["intercept"] == row["intercept"] else "nan",
                "r2": f"{row['r2']:.3f}" if row["r2"] == row["r2"] else "nan",
            })

    print(f"{'delay':>6} {'n':>4} {'ttff':>9} {'nav->t0':>9} {'e2e':>9} {'e2e_net':>9} {'e2e P90':>9} {'e2e sd':>8}")
    for row in curve:
        print(
            f"{row['delay_ms']:>6} {row['n']:>4} "
            f"{row['ttff_render_ms_mean']:>9.1f} {row['nav_to_click_ms_mean']:>9.1f} "
            f"{row['e2e_ms_mean']:>9.1f} {row['e2e_net_ms_mean']:>9.1f} "
            f"{row['e2e_ms_p90']:>9.1f} {row['e2e_ms_sd']:>8.1f}"
        )
    print()
    for row in fits:
        print(
            f"{row['segment']:>9} {row['metric']:>5} n={row['n']:>2} "
            f"slope={row['slope']:>7.3f} intercept={row['intercept']:>9.1f} r2={row['r2']:>6.3f}"
        )
    print()
    print("wrote", curve_path)
    print("wrote", fit_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
