#!/usr/bin/env python3
"""batch13 派生量：delay 曲线斜率拟合 + 复合档起播字节 B 反解。

输入：本目录 summary_single.csv / summary_compound.csv（由 ../batch12_repeat/analyze.py 生成）
输出：本目录 summary_fit.csv

口径：
  - delay 组：对 (delay_ms, mean_ms) 做最小二乘直线拟合，斜率单位 ms TTFF / ms 单向下行延迟。
  - 复合档：B = (mean_100kbit - mean_150kbit) / (1/12500 - 1/18750)，单位 B/s；
    n 归属 = round(B / 32768) 仅作参考，不当作结论（复合档离散大，红线见 FINDINGS_v0.10）。
  - page_timeout 视为 TTFF > runner --timeout 的右删失，样本已被排除，B 反解对含删失素材只作下界参考。
"""

from __future__ import annotations

import csv
import io
import os

HERE = os.path.dirname(os.path.abspath(__file__))
RATE_75 = 75_000 / 8    # 9375 B/s
RATE_100 = 100_000 / 8  # 12500 B/s
RATE_150 = 150_000 / 8  # 18750 B/s

TIER_75 = "75kbit+40ms+1%loss"
TIER_100 = "100kbit+40ms+1%loss"
TIER_150 = "150kbit+40ms+1%loss"


def load(path: str) -> list[dict]:
    with io.open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def fit_delay(rows: list[dict], floor_ms: float = 0.0, tag: str = "delay_fit") -> dict:
    pts = [(float(r["level"].rstrip("ms")), float(r["mean_ms"]))
           for r in rows if r["group"] == "delay" and r["level"].endswith("ms")]
    pts = [(x, y) for x, y in pts if x >= floor_ms]
    pts.sort()
    n = len(pts)
    sx = sum(x for x, _ in pts)
    sy = sum(y for _, y in pts)
    sxx = sum(x * x for x, _ in pts)
    sxy = sum(x * y for x, y in pts)
    slope = (n * sxy - sx * sy) / (n * sxx - sx * sx)
    intercept = (sy - slope * sx) / n
    ybar = sy / n
    ss_tot = sum((y - ybar) ** 2 for _, y in pts)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in pts)
    return {
        "kind": tag,
        "slope_ms_per_ms": round(slope, 3),
        "intercept_ms": round(intercept, 1),
        "r2": round(1 - ss_res / ss_tot, 4),
        "n_points": n,
        "points": ";".join(f"{x:g}:{y:.1f}" for x, y in pts),
    }


def back_solve(compound: list[dict], slow_tier: str = TIER_100, slow_rate: float = RATE_100,
               fast_tier: str = TIER_150, fast_rate: float = RATE_150,
               kind: str = "compound_B", stat: str = "mean") -> list[dict]:
    """B = (mean_slow - mean_fast) / (1/slow_rate - 1/fast_rate)，单位 B，输出 KiB。

    slow_tier 是带宽更小的档（TTFF 更长）。两组带宽对可独立反解，用于互相校验。
    """
    col = "p50_ms" if stat == "p50" else "mean_ms"
    by_media: dict[str, dict[str, float]] = {}
    for r in compound:
        if not r.get(col):
            continue
        by_media.setdefault(r["media"], {})[r["tier"]] = float(r[col])
    out = []
    for media, m in by_media.items():
        lo = m.get(slow_tier)
        hi = m.get(fast_tier)
        if lo is None or hi is None:
            continue
        b = (lo - hi) / 1000.0 / (1 / slow_rate - 1 / fast_rate)
        out.append({
            "kind": kind,
            "stat": stat,
            "media": media,
            "mean_slow_ms": round(lo, 1),
            "mean_fast_ms": round(hi, 1),
            "B_kib": round(b / 1024, 1),
            "n_steps_ref": round(b / 32768, 2),
        })
    out.sort(key=lambda r: r["B_kib"])
    return out


def cross_check(bs_a: list[dict], bs_b: list[dict]) -> list[dict]:
    """两组带宽对反解出的 B 逐素材比对，相对偏差大说明线性假设或样本不足。"""
    a = {r["media"]: r["B_kib"] for r in bs_a}
    b = {r["media"]: r["B_kib"] for r in bs_b}
    out = []
    for media in sorted(set(a) & set(b)):
        if not a[media]:
            continue
        out.append({
            "kind": "compound_B_cross",
            "media": media,
            "B_100_150_kib": a[media],
            "B_75_100_kib": b[media],
            "rel_diff_pct": round((b[media] - a[media]) / a[media] * 100, 1),
        })
    return out


def write_csv(path: str, rows: list[dict]) -> None:
    keys: list[str] = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with io.open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, restval="")
        w.writeheader()
        w.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="delay 斜率拟合与复合档 B 反解")
    ap.add_argument("--dir", default=HERE,
                    help="summary_single.csv / summary_compound.csv 所在目录与输出目录，默认本目录")
    args = ap.parse_args(argv)
    d = args.dir
    single = load(os.path.join(d, "summary_single.csv"))
    compound = load(os.path.join(d, "summary_compound.csv"))
    fit_all = fit_delay(single, 0.0, "delay_fit_all")
    fit_lin = fit_delay(single, 30.0, "delay_fit_ge30")
    fit_lin25 = fit_delay(single, 25.0, "delay_fit_ge25")
    bs = back_solve(compound, TIER_100, RATE_100, TIER_150, RATE_150, "compound_B_100_150")
    bs75 = back_solve(compound, TIER_75, RATE_75, TIER_100, RATE_100, "compound_B_75_100")
    bs_med = back_solve(compound, TIER_100, RATE_100, TIER_150, RATE_150,
                        "compound_B_100_150", "p50")
    bs75_med = back_solve(compound, TIER_75, RATE_75, TIER_100, RATE_100,
                          "compound_B_75_100", "p50")
    cross = cross_check(bs, bs75)
    cross_med = [dict(r, kind="compound_B_cross_p50") for r in cross_check(bs_med, bs75_med)]
    write_csv(os.path.join(d, "summary_fit.csv"),
              [fit_all, fit_lin, fit_lin25] + bs + bs75 + bs_med + bs75_med + cross + cross_med)
    for f in (fit_all, fit_lin, fit_lin25):
        print(f"{f['kind']}: slope={f['slope_ms_per_ms']} ms/ms, intercept={f['intercept_ms']} ms, "
              f"R2={f['r2']}, points={f['points']}")
    for r in bs + bs75 + bs_med + bs75_med:
        print(f"{r['kind']:18} {r['media']:32} slow={r['mean_slow_ms']:8.1f} fast={r['mean_fast_ms']:8.1f} "
              f"B={r['B_kib']:6.1f} KiB n_ref={r['n_steps_ref']}")
    for r in cross + cross_med:
        print(f"cross {r['media']:32} B_100_150={r['B_100_150_kib']:6.1f} "
              f"B_75_100={r['B_75_100_kib']:6.1f} rel={r['rel_diff_pct']:+.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
