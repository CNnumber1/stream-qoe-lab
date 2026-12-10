"""batch09_ttff 样本合并：把多份 runner 输出合并成统一 samples.csv。

早期原型分批跑过多次（不同命名、不同列、中途修复过端口/profile 复用问题），
本脚本负责把它们对齐成一张表，并用 ffprobe 补齐旧批次缺失的 `first_kf_bytes`。

## 批次构成（写入 source_batch 列）

| source_csv | 限速档 | 素材 | 状态 |
|---|---|---|---|
| `gB_lowbw.csv` | 150k / 100k | 源1/源2 × 200k/1500k/3000k | 稳定，重复偏差 < 0.81% |
| `gA_src12.csv` + `gA_src1_fix.csv` | 0 / 1000k | 源1/源2 × 200k/300k/600k/1500k | 可用，但 0kbps 档信噪比差 |
| `gA_src3.csv` | 0 / 1000k | 源3 × 200k/300k/600k/1500k | 跑批被中断，含 1 个 timeout，仅作参考 |

## 0kbps 档为什么单独标注

不限速时 TTFF 退化为「本地内存里取首帧」，同一素材重复间可差 15 倍（11ms vs 160ms），
被 Chrome 冷启动、SwiftShader 首次着色器编译、OS page cache 主导。它不是链路受限场景，
不能和限速档并列做「码率 -> TTFF」回归。分析时用 `quality_flag` 区分。
"""
from __future__ import annotations

import argparse
import csv
import subprocess
from pathlib import Path

COLS = [
    "source_batch", "media", "kbps_limit", "rep", "ok", "error",
    "ttff_render_ms", "ttff_compositor_ms", "decode_ready_ms", "playing_ms",
    "first_kf_bytes", "media_bytes", "quality_flag",
]


def first_kf(ffprobe: str, path: Path) -> int | None:
    if not path.exists() or not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "packet=size,flags", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=120,
        ).stdout
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split(",")
        if len(parts) >= 2 and "K" in parts[1]:
            return int(parts[0])
    return None


def quality_flag(row: dict, batch: str) -> str:
    if str(row.get("ok")).lower() != "true":
        return "failed"
    if batch == "gA_src3":
        return "interrupted_batch"
    if int(float(row["kbps_limit"])) == 0:
        return "unlimited_noisy"
    return "ok"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-dir", required=True)
    ap.add_argument("--media-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ffprobe", default="ffprobe")
    a = ap.parse_args()

    raw = Path(a.raw_dir)
    media_dir = Path(a.media_dir)
    kf_cache: dict[str, int | None] = {}
    rows: list[dict] = []

    sources = [("gB_lowbw", "gB_lowbw.csv"),
               ("gA_src12", "gA_src12.csv"),
               ("gA_src1_fix", "gA_src1_fix.csv"),
               ("gA_src3", "gA_src3.csv")]

    for batch, fname in sources:
        p = raw / fname
        if not p.exists():
            print(f"skip missing: {fname}")
            continue
        with p.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                media = r["media"]
                if media not in kf_cache:
                    mpath = media_dir / media
                    kf_cache[media] = first_kf(a.ffprobe, mpath)
                    if mpath.exists():
                        kf_cache[f"__size__{media}"] = mpath.stat().st_size
                rows.append({
                    "source_batch": batch,
                    "media": media,
                    "kbps_limit": r["kbps_limit"],
                    "rep": r["rep"],
                    "ok": r.get("ok"),
                    "error": r.get("error") or "",
                    "ttff_render_ms": r.get("ttff_render_ms") or "",
                    "ttff_compositor_ms": r.get("ttff_compositor_ms") or "",
                    "decode_ready_ms": r.get("decode_ready_ms") or "",
                    "playing_ms": r.get("playing_ms") or "",
                    "first_kf_bytes": kf_cache[media] or "",
                    "media_bytes": kf_cache.get(f"__size__{media}") or "",
                    "quality_flag": quality_flag(r, batch),
                })

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)

    ok = sum(1 for r in rows if r["quality_flag"] in ("ok", "unlimited_noisy"))
    print(f"samples: {len(rows)} 行, 可用 {ok} 行 -> {out}")
    by = {}
    for r in rows:
        by[r["quality_flag"]] = by.get(r["quality_flag"], 0) + 1
    print("quality_flag 分布:", by)


if __name__ == "__main__":
    main()
