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
RATE_100 = 100_000 / 8  # 12500 B/s
RATE_150 = 150_000 / 8  # 18750 B/s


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


def back_solve(compound: list[dict]) -> list[dict]:
    by_media: dict[str, dict[str, float]] = {}
    for r in compound:
        by_media.setdefault(r["media"], {})[r["tier"]] = float(r["mean_ms"])
    out = []
    for media, m in by_media.items():
        lo = m.get("100kbit+40ms+1%loss")
        hi = m.get("150kbit+40ms+1%loss")
        if lo is None or hi is None:
            continue
        b = (lo - hi) / 1000.0 / (1 / RATE_100 - 1 / RATE_150)
        out.append({
            "kind": "compound_B",
            "media": media,
            "mean_100kbit_ms": round(lo, 1),
            "mean_150kbit_ms": round(hi, 1),
            "B_kib": round(b / 1024, 1),
            "n_steps_ref": round(b / 32768, 2),
        })
    out.sort(key=lambda r: r["B_kib"])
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


def main() -> int:
    single = load(os.path.join(HERE, "summary_single.csv"))
    compound = load(os.path.join(HERE, "summary_compound.csv"))
    fit_all = fit_delay(single, 0.0, "delay_fit_all")
    fit_lin = fit_delay(single, 30.0, "delay_fit_ge30")
    bs = back_solve(compound)
    write_csv(os.path.join(HERE, "summary_fit.csv"), [fit_all, fit_lin] + bs)
    for f in (fit_all, fit_lin):
        print(f"{f['kind']}: slope={f['slope_ms_per_ms']} ms/ms, intercept={f['intercept_ms']} ms, "
              f"R2={f['r2']}, points={f['points']}")
    for r in bs:
        print(f"{r['media']:32} 100k={r['mean_100kbit_ms']:8.1f} 150k={r['mean_150kbit_ms']:8.1f} "
              f"B={r['B_kib']:6.1f} KiB n_ref={r['n_steps_ref']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
