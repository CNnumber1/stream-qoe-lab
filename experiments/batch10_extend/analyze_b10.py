"""batch10_extend 分析：按「起播字节台阶」口径汇总 TTFF，而不是单一经验系数。

## 为什么换口径

batch09 的结论是「约 34KB 客户端起播字节下限」，用相邻两档限速反解
`B = (t_lo - t_hi) / (1/bw_lo - 1/bw_hi)`。batch10 把素材扩到 12 源 × 5 档、限速档扩到 6 档后发现：
反解出的 B 不是连续量，而是**量化在 32KiB 读块的整数倍**上（64 个反解点，组内 sd ≤ 0.40KiB）。
所以本脚本按「台阶」输出：

- `block` / `offset`：`B ≈ block * n + offset` 的最小二乘拟合（迭代收敛 n，不硬编码 32）；
- `n_step`：该变体的起播字节落在第几个台阶；
- `B_kib`：反解起播字节（KiB）。

单位一律 KiB：kbps 是十进制比特率，100kbps = 100000/8/1024 = 12.207 KiB/s。
batch09 用十进制 KB 说「约 34KB」，换成 KiB 后即 33.1KiB = 32KiB 块 + 约 1KiB，是 n=1 档而非「下限」。

## 反解配对

固定取**最小两个非零限速档**（100k / 150k）反解，跨档外推留给 `--band-pairs` 校验。
用最小档是因为低速下 32KiB 一块要下 2.62s，量化误差（±50ms 时间片）折算成字节最小；
600 / 1000 kbps 档的 50ms 折字节已达 3.7 / 6.1KiB，占一块的 11% / 19%，反解值只反映采样分辨率。

## 输出

- `summary_media_kbps.csv`：media × kbps 的均值/标准差/样本数（结论数据）
- `summary_steps.csv`：media 级台阶归属与反解字节（主表）
- `summary_consistency.csv`：同一变体在不同限速档对之间反解的一致性（带宽无关性验证）
"""
from __future__ import annotations

import argparse
import csv
import statistics
from pathlib import Path


def load(path: Path) -> tuple[dict[tuple[str, int], list[float]], dict[str, str], dict[str, int]]:
    agg: dict[tuple[str, int], list[float]] = {}
    grp: dict[str, str] = {}
    kf: dict[str, int] = {}
    with path.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["quality_flag"] != "ok":
                continue
            if not r["ttff_render_ms"]:
                continue
            agg.setdefault((r["media"], int(r["kbps_limit"])), []).append(float(r["ttff_render_ms"]))
            grp[r["media"]] = r.get("group", "")
            if r.get("first_kf_bytes"):
                kf[r["media"]] = int(r["first_kf_bytes"])
    return agg, grp, kf


def estimate_block(bs: list[float]) -> tuple[float, float]:
    """台阶拟合：B ≈ block * n + offset，block / offset 都由数据回归得出，不硬编码。

    先用最小 B 当台阶初值分组，再对 (n, B) 做最小二乘，迭代两轮让 n 收敛。
    offset 吸收 moov、页面导航等固定开销。
    """
    block, offset = min(bs), 0.0
    for _ in range(3):
        ns = [max(1, round((b - offset) / block)) for b in bs]
        m = len(ns)
        sx, sy = sum(ns), sum(bs)
        sxx = sum(n * n for n in ns)
        sxy = sum(n * b for n, b in zip(ns, bs))
        denom = m * sxx - sx * sx
        if denom == 0:
            break
        block = (m * sxy - sx * sy) / denom
        offset = (sy - block * sx) / m
    return block, offset


def solve_b(d: dict[int, float], lo: int, hi: int) -> float | None:
    """B = (t_lo - t_hi) / (1/bw_lo - 1/bw_hi)。

    单位取 **KiB**：kbps 是十进制比特率，100kbps = 100000/8/1024 = 12.207 KiB/s。
    batch09 用十进制 KB 输出（约 34KB），换算成 KiB 后发现台阶严格是 32KiB 整数倍，
    所以这里统一用 KiB，避免两种进制混着说。
    """
    if lo not in d or hi not in d or lo == hi:
        return None
    bw_lo, bw_hi = lo * 1000 / 8 / 1024, hi * 1000 / 8 / 1024
    return (d[lo] / 1000.0 - d[hi] / 1000.0) / (1 / bw_lo - 1 / bw_hi)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", required=True)
    ap.add_argument("--media-manifest", default="")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--band-pairs", default="100:150,150:200,200:400,600:1000")
    a = ap.parse_args()

    agg, grp, kf_csv = load(Path(a.samples))
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1) media × kbps
    mk_rows = []
    per_media: dict[str, dict[int, float]] = {}
    for (media, kbps), vals in sorted(agg.items()):
        mean = statistics.mean(vals)
        sd = statistics.pstdev(vals) if len(vals) > 1 else 0.0
        cv = sd / mean * 100 if mean else 0.0
        mk_rows.append({"media": media, "kbps_limit": kbps, "n": len(vals),
                        "mean_ms": round(mean, 1), "sd_ms": round(sd, 2), "cv_pct": round(cv, 2)})
        per_media.setdefault(media, {})[kbps] = mean

    # 2) 自估读块大小：全量 B 的台阶拟合（不硬编码 32KB）
    raw_bs = [b for m, d in per_media.items() if (b := solve_b(d, 100, 150))]
    block, offset = estimate_block(raw_bs)

    # 3) media 级台阶表
    step_rows = []
    kf_map = {}
    if a.media_manifest:
        import json
        man = json.load(open(a.media_manifest, encoding="utf-8"))
        for asset in man.get("assets", man if isinstance(man, list) else []):
            if isinstance(asset, dict) and "file" in asset:
                kf_map[asset["file"]] = asset.get("first_kf_bytes")
    for media, v in kf_csv.items():
        kf_map.setdefault(media, v)
    for media, d in sorted(per_media.items()):
        b = solve_b(d, 100, 150)
        if not b:
            continue
        step_rows.append({"media": media,
                          "group": grp.get(media, ""),
                          "first_kf_bytes": kf_map.get(media, ""),
                          "B_kib": round(b, 1),
                          "n_step": max(1, round((b - offset) / block)),
                          })
    step_rows.sort(key=lambda r: r["B_kib"])
    for r in step_rows:
        r["fit_kib"] = round(r["n_step"] * block + offset, 2)
        r["residual_kib"] = round(r["B_kib"] - r["fit_kib"], 2)

    # 4) 跨限速档一致性
    pairs = [tuple(int(x) for x in p.split(":")) for p in a.band_pairs.split(",") if p]
    cons_rows = []
    for media, d in sorted(per_media.items()):
        rec = {"media": media}
        vals = []
        for lo, hi in pairs:
            b = solve_b(d, lo, hi)
            rec[f"B_{lo}_{hi}"] = round(b, 1) if b else ""
            if b:
                vals.append(b)
        if len(vals) >= 2:
            base = statistics.median(vals)
            rec["spread_pct"] = round((max(vals) - min(vals)) / base * 100, 2)
        cons_rows.append(rec)

    def dump(name: str, rows: list[dict]) -> None:
        if not rows:
            return
        p = out_dir / name
        keys: list[str] = []
        for r in rows:
            for k in r:
                if k not in keys:
                    keys.append(k)
        with p.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(rows)
        print(f"wrote {p} ({len(rows)} 行)")

    dump("summary_media_kbps.csv", mk_rows)
    dump("summary_steps.csv", step_rows)
    dump("summary_consistency.csv", cons_rows)

    steps: dict[int, list[float]] = {}
    for r in step_rows:
        steps.setdefault(r["n_step"], []).append(r["B_kib"])
    print(f"\n台阶拟合 B = {block:.2f} * n + {offset:.2f} KiB（{len(raw_bs)} 个反解 B 最小二乘，迭代收敛）")
    print("台阶分布：")
    for n in sorted(steps):
        v = steps[n]
        kfs = [r["first_kf_bytes"] for r in step_rows if r["n_step"] == n and r["first_kf_bytes"]]
        kf_txt = f" kf={min(kfs)/1024:.1f}~{max(kfs)/1024:.1f}KiB" if kfs else ""
        print(f"  n={n}: B_mean={statistics.mean(v):.1f}KiB sd={statistics.pstdev(v):.2f} count={len(v)}{kf_txt}")
    resid = [abs(r["residual_kib"]) for r in step_rows]
    rel = max(abs(r["residual_kib"]) / r["B_kib"] * 100 for r in step_rows)
    print(f"台阶残差 |B - (block*n+offset)|: max={max(resid):.2f}KiB 相对误差 max={rel:.2f}%")


if __name__ == "__main__":
    main()
