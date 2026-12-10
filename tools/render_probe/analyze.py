"""TTFF 渲染侧探针分析：把多份 runner 输出 CSV 汇总成 summary.csv / summary.md。

## 聚合

按 `(media, kbps_limit)` 聚合 `ttff_render_ms`：n / mean / std / min / max / cv。
同档重复偏差用 cv（标准差/均值）表示，v0.7 批次实测 cv < 1%。

## 起播所需字节数反解（v0.7 核心解释变量）

对同一素材的两个限速档（kbps1 < kbps2），起播过程近似为

    t = B / bw + c        bw = kbps * 1000 / 8  (B/s)

两式相减消掉固定开销 c：

    B = (t1 - t2) / (1/bw1 - 1/bw2)

`B` 即「起播所需字节数」。它不等于首关键帧（Chrome 还会预取少量后续帧并存在
最小起播缓冲），但 v0.7 的 6 个素材显示两者高度同向：
首关键帧 10.3KB 与 37.8KB 的同等码率（都是 1500k、文件都 1468KB）素材，
B 分别为 33.8KB 与 99.7KB，TTFF 差 3.0 倍。因此平均码率不足以预测起播体验。

反解结果为 `bytes_required_est`，属于**派生量**：只在同一素材至少有 2 个非零带宽档时给出，
且固定取最小的那两个档（跨度小、固定开销残差放大也小）。

## 不做的事

不做插值兜底、不把失败样本当作 0、不跨 netem 条件混算。
"""
from __future__ import annotations

import argparse
import csv
import statistics
from collections import defaultdict
from pathlib import Path


def load(paths: list[Path]) -> list[dict]:
    rows: list[dict] = []
    for p in paths:
        if not p.exists():
            continue
        with p.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                r["source_csv"] = p.name
                rows.append(r)
    return rows


def fnum(v):
    if v in (None, "", "None", "null"):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", default="TTFF 渲染侧基线")
    ap.add_argument("--where", nargs="*", default=[],
                    help="行过滤，形如 source_batch=gB_lowbw quality_flag=ok")
    a = ap.parse_args()

    rows = load([Path(p) for p in a.csv])
    for cond in a.where:
        if "=" not in cond:
            continue
        k, v = cond.split("=", 1)
        rows = [r for r in rows if str(r.get(k)) == v]
    if not rows:
        raise SystemExit("没有可用数据")

    ok_rows = [r for r in rows if str(r.get("ok")).lower() == "true"
               and fnum(r.get("ttff_render_ms")) is not None]
    fail_rows = [r for r in rows if r not in ok_rows]

    # ---- 按 (media, kbps) 聚合 ----
    groups: dict[tuple[str, int], list[float]] = defaultdict(list)
    meta: dict[str, dict] = {}
    for r in ok_rows:
        key = (r["media"], int(float(r["kbps_limit"])))
        groups[key].append(fnum(r["ttff_render_ms"]))
        meta.setdefault(r["media"], {
            "first_kf_bytes": fnum(r.get("first_kf_bytes")),
            "media_bytes": fnum(r.get("media_bytes")),
            "netem": r.get("netem") or "",
        })

    agg = []
    for (media, kbps), vals in sorted(groups.items()):
        mean = statistics.fmean(vals)
        std = statistics.pstdev(vals) if len(vals) > 1 else 0.0
        agg.append({
            "media": media,
            "kbps_limit": kbps,
            "n": len(vals),
            "ttff_render_ms_mean": round(mean, 1),
            "ttff_render_ms_std": round(std, 1),
            "ttff_render_ms_min": round(min(vals), 1),
            "ttff_render_ms_max": round(max(vals), 1),
            "cv_pct": round(std / mean * 100, 2) if mean else None,
            "first_kf_bytes": meta[media]["first_kf_bytes"],
            "media_bytes": meta[media]["media_bytes"],
        })

    # ---- 起播所需字节数反解 ----
    by_media: dict[str, list[dict]] = defaultdict(list)
    for g in agg:
        by_media[g["media"]].append(g)
    est: dict[str, float] = {}
    for media, gs in by_media.items():
        gs = [g for g in gs if g["kbps_limit"] > 0]
        if len(gs) < 2:
            continue
        gs.sort(key=lambda x: x["kbps_limit"])
        # 固定取最小的两个非零带宽档：跨度越小，固定开销 c 的残差放大越小；
        # 也让「低带宽组」与「全量」两种切法对同一素材给出同一个反解值。
        lo, hi = gs[0], gs[1]
        bw_lo = lo["kbps_limit"] * 1000 / 8
        bw_hi = hi["kbps_limit"] * 1000 / 8
        t_lo = lo["ttff_render_ms_mean"] / 1000
        t_hi = hi["ttff_render_ms_mean"] / 1000
        denom = (1 / bw_lo) - (1 / bw_hi)
        if denom <= 0:
            continue
        est[media] = (t_lo - t_hi) / denom
    for g in agg:
        b = est.get(g["media"])
        g["bytes_required_est"] = round(b) if b else None
        g["bytes_required_over_kf"] = (
            round(b / g["first_kf_bytes"], 2)
            if b and g["first_kf_bytes"] else None
        )

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    csv_path = out.with_suffix(".csv")
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(agg[0].keys()))
        w.writeheader()
        w.writerows(agg)

    # ---- summary.md ----
    lines = [f"# {a.title}", ""]
    lines.append(f"- 原始行数 {len(rows)}，有效 {len(ok_rows)}，失败 {len(fail_rows)}")
    lines.append(f"- 数据源：{', '.join(sorted({r['source_csv'] for r in rows}))}")
    lines.append("")
    lines.append("## 聚合结果")
    lines.append("")
    lines.append("| 素材 | 限速kbps | n | TTFF均值ms | std | min | max | cv% | 首关键帧B | 文件KB | 起播所需B(反解) | B/首帧 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for g in agg:
        kb = g["media_bytes"] / 1024 if g["media_bytes"] else None
        lines.append(
            f"| {g['media']} | {g['kbps_limit']} | {g['n']} | "
            f"{g['ttff_render_ms_mean']} | {g['ttff_render_ms_std']} | "
            f"{g['ttff_render_ms_min']} | {g['ttff_render_ms_max']} | "
            f"{g['cv_pct']} | {g['first_kf_bytes']} | "
            f"{round(kb) if kb else ''} | "
            f"{g['bytes_required_est'] or ''} | "
            f"{g['bytes_required_over_kf'] or ''} |"
        )
    lines.append("")
    lines.append("口径：`ttff_render_ms` = 首帧 rVFC 回调 - 播放请求（浏览器就绪后设置 src 的时刻）。")
    lines.append("`bytes_required_est` 为派生量，由同素材两档带宽反解，不是直接测量值。")
    if fail_rows:
        lines.append("")
        lines.append("## 失败样本")
        lines.append("")
        for r in fail_rows[:20]:
            lines.append(f"- {r['media']} @{r['kbps_limit']}k rep{r['rep']}: {r.get('error')}")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"summary.csv -> {csv_path}")
    print(f"summary.md  -> {out.with_suffix('.md')}")


if __name__ == "__main__":
    main()
