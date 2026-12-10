"""v0.7 渲染侧 TTFF 分析脚本的边界测试。

钉住三件事：
1. 起播字节反解的数学正确性（用已知 B 与 c 造数据，看能否还原）。
2. 不插值兜底：同素材只有一个带宽档时 `bytes_required_est` 必须留空。
3. 失败样本不计入均值，也不当 0 参与计算。

对应 `tools/render_probe/analyze.py`，结论见 `docs/FINDINGS_v0.7.md`。
"""
from __future__ import annotations

import csv
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ANALYZE = ROOT / "tools" / "render_probe" / "analyze.py"

HEADER = ["media", "kbps_limit", "rep", "ok", "error", "ttff_render_ms",
          "ttff_compositor_ms", "decode_ready_ms", "playing_ms",
          "first_kf_bytes", "media_bytes"]


def write_csv(path: Path, rows: list[dict]) -> Path:
    # 允许行里带额外列（如 quality_flag），否则 DictWriter 会把它们丢掉
    extra = [k for k in rows[0] if k not in HEADER] if rows else []
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=HEADER + extra)
        w.writeheader()
        w.writerows(rows)
    return path


def run(analyze_csv: Path, out_md: Path, *extra: str) -> dict[str, dict]:
    subprocess.run(
        [sys.executable, str(ANALYZE), "--csv", str(analyze_csv),
         "--out", str(out_md), *extra],
        check=True, capture_output=True,
    )
    with out_md.with_suffix(".csv").open(encoding="utf-8-sig") as f:
        return {(r["media"], r["kbps_limit"]): r for r in csv.DictReader(f)}


def synth(media: str, kbps: int, t_ms: float, ok: bool = True,
          kf: int = 4000) -> dict:
    return {
        "media": media, "kbps_limit": kbps, "rep": 1,
        "ok": str(ok).lower(), "error": "" if ok else "server_port_timeout",
        "ttff_render_ms": f"{t_ms:.1f}" if ok else "",
        "ttff_compositor_ms": f"{t_ms - 5:.1f}" if ok else "",
        "decode_ready_ms": "", "playing_ms": "",
        "first_kf_bytes": kf, "media_bytes": 300000,
    }


def test_bytes_required_recovered_from_synthetic(tmp_path: Path) -> None:
    """t = B/bw + c 造数据，反解应还原 B。"""
    B = 33000.0          # 起播所需字节
    c = 0.020            # 固定开销 20ms
    rows = []
    for kbps in (150, 100):
        bw = kbps * 1000 / 8
        rows.append(synth("m1.mp4", kbps, (B / bw + c) * 1000))
    agg = run(write_csv(tmp_path / "in.csv", rows), tmp_path / "out.md")

    got = float(agg[("m1.mp4", "150")]["bytes_required_est"])
    assert got == pytest.approx(B, rel=1e-3), f"反解 {got} 偏离真值 {B}"


def test_single_bitrate_leaves_estimate_empty(tmp_path: Path) -> None:
    """只有一个带宽档时不许插值兜底，必须留空。"""
    rows = [synth("m1.mp4", 1000, 262.0)]
    agg = run(write_csv(tmp_path / "in.csv", rows), tmp_path / "out.md")

    assert agg[("m1.mp4", "1000")]["bytes_required_est"] == ""
    assert agg[("m1.mp4", "1000")]["bytes_required_over_kf"] == ""


def test_failed_samples_not_averaged_not_zeroed(tmp_path: Path) -> None:
    """失败样本不能当 0 拉低均值，也不能算进 n。"""
    rows = [
        synth("m1.mp4", 1000, 300.0),
        synth("m1.mp4", 1000, 320.0),
        synth("m1.mp4", 1000, 0.0, ok=False),
    ]
    agg = run(write_csv(tmp_path / "in.csv", rows), tmp_path / "out.md")

    g = agg[("m1.mp4", "1000")]
    assert g["n"] == "2"
    assert float(g["ttff_render_ms_mean"]) == pytest.approx(310.0, abs=0.1)
    assert float(g["ttff_render_ms_min"]) == pytest.approx(300.0, abs=0.1)


def test_cv_reflects_repeat_spread(tmp_path: Path) -> None:
    rows = [
        synth("m1.mp4", 1000, 100.0),
        synth("m1.mp4", 1000, 300.0),
    ]
    agg = run(write_csv(tmp_path / "in.csv", rows), tmp_path / "out.md")

    # 均值 200，总体标准差 100 -> cv 50%
    assert float(agg[("m1.mp4", "1000")]["cv_pct"]) == pytest.approx(50.0, abs=0.01)


def test_where_filter_excludes_noisy_tier(tmp_path: Path) -> None:
    """0kbps 噪声层可被 --where 排除。"""
    rows = [synth("m1.mp4", 0, 12.0), synth("m1.mp4", 1000, 262.0)]
    for r in rows:
        r["quality_flag"] = "unlimited_noisy" if r["kbps_limit"] == 0 else "ok"
    agg = run(write_csv(tmp_path / "in.csv", rows), tmp_path / "out.md",
              "--where", "quality_flag=ok")

    assert ("m1.mp4", "0") not in agg
    assert ("m1.mp4", "1000") in agg


def test_empty_after_filter_fails_loudly(tmp_path: Path) -> None:
    rows = [synth("m1.mp4", 1000, 262.0)]
    rows[0]["quality_flag"] = "ok"
    with pytest.raises(subprocess.CalledProcessError):
        run(write_csv(tmp_path / "in.csv", rows), tmp_path / "out.md",
            "--where", "quality_flag=nonexistent")
