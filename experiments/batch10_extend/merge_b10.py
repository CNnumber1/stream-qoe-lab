"""batch10_extend 样本合并：把 batch10 各分组 runner 输出合并成统一 samples.csv。

batch10 的目标是把 batch09 的「约 34KB 起播字节下限 + 首关键帧主导」结论做扎实：
素材从 3 个源扩到 12 个源 × 5 码率档 = 60 个变体，限速档从 2 个扩到 6 个，
并补了 GOP 结构对照组。

## 分组（写入 source_batch / group 列）

| source_csv | 组 | 限速档 | 素材 | 用途 |
|---|---|---|---|---|
| `b10_p1_lowbw.csv` | main | 100k / 150k | 2 源 × 5 档 | 主实验 |
| `b10_p1_mid.csv` | main | 600k / 1000k | 2 源 × 5 档 | 主实验（中速档，校验台阶与带宽无关） |
| `b10_p2.csv` ~ `b10_p6.csv` | main | 100k / 150k | 2 源 × 5 档 | 主实验 |
| `b10_step.csv` | step_verify | 200k / 400k | 4 个代表变体 | 台阶验证（1 台阶 vs 2 台阶） |
| `b10_g25.csv` | gop_control | 100k / 150k | 2 源 × 2 档 × GOP=25 | GOP 结构对照 |
| `b10_smoke.csv` / `b10_leakcheck.csv` | debug | 100k / 150k | 少数变体 | 打点与防泄漏验证，不进结论 |

## 为什么不把 debug 计入

`b10_smoke` 是 runner 修补前的单条打点，`b10_leakcheck` 是修补 Chrome 残留后的连通性验证，
两者素材与限速档跟主实验重合，计入会让同一变体权重翻倍。分析时按 `quality_flag=ok` 过滤。
"""
from __future__ import annotations

import argparse
import csv
import subprocess
from pathlib import Path

COLS = [
    "source_batch", "group", "media", "kbps_limit", "rep", "ok", "error",
    "ttff_render_ms", "ttff_compositor_ms", "decode_ready_ms", "playing_ms",
    "first_kf_bytes", "media_bytes", "quality_flag",
]

GROUPS = {
    "b10_p1_lowbw": "main",
    "b10_p1_mid": "main",
    "b10_p2": "main",
    "b10_p3": "main",
    "b10_p4": "main",
    "b10_p5": "main",
    "b10_p6": "main",
    "b10_step": "step_verify",
    "b10_g25": "gop_control",
    "b10_smoke": "debug",
    "b10_leakcheck": "debug",
}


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
    size_cache: dict[str, int | None] = {}
    rows: list[dict] = []

    for batch, group in GROUPS.items():
        p = raw / f"{batch}.csv"
        if not p.exists():
            print(f"skip missing: {p.name}")
            continue
        with p.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                media = r["media"]
                if media not in kf_cache:
                    mpath = media_dir / media
                    kf_cache[media] = first_kf(a.ffprobe, mpath)
                    size_cache[media] = mpath.stat().st_size if mpath.exists() else None
                ok = str(r.get("ok")).lower() == "true"
                rows.append({
                    "source_batch": batch,
                    "group": group,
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
                    "media_bytes": size_cache[media] or "",
                    "quality_flag": "ok" if (ok and group != "debug") else ("debug" if ok else "failed"),
                })

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)

    print(f"samples: {len(rows)} 行 -> {out}")
    for key in ("group", "quality_flag"):
        by: dict[str, int] = {}
        for r in rows:
            by[r[key]] = by.get(r[key], 0) + 1
        print(f"  {key}: {by}")
    uniq = {(r["media"], r["kbps_limit"]) for r in rows if r["quality_flag"] == "ok"}
    print(f"  可用 (media, kbps) 组合: {len(uniq)}")


if __name__ == "__main__":
    main()
