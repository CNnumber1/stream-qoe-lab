"""v0.11 batch13_delay_fine 派生量的口径测试。

钉住四件事：
1. `fit_delay` 的 OLS 结果：完美线性输入下斜率/截距/R² 必须精确（R² = 1）。
2. `floor_ms` 只影响参与拟合的点，不改变其余点的取值（≥30 ms 段拟合与全段拟合必须给不同斜率）。
3. `back_solve` 的 B 公式：`(mean100 - mean150) / (1/12500 - 1/18750)`，缺任一带宽档时跳过该素材。
4. `write_csv` 的并集表头：不同 kind 的行字段并集，缺失值留空。

对应 `experiments/batch13_delay_fine/fit.py`，结论见 `docs/FINDINGS_v0.11.md`。
"""
from __future__ import annotations

import csv
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIT = ROOT / "experiments" / "batch13_delay_fine" / "fit.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("fit_b13", FIT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load_module()


def single_row(level: str, mean: float) -> dict:
    return {"group": "delay", "level": level, "mean_ms": str(mean)}


def test_fit_delay_perfect_line():
    rows = [single_row("0ms", 100.0), single_row("50ms", 150.0), single_row("100ms", 200.0)]
    out = mod.fit_delay(rows, 0.0, "t")
    assert out["kind"] == "t"
    assert out["n_points"] == 3
    assert abs(out["slope_ms_per_ms"] - 1.0) < 1e-9
    assert abs(out["intercept_ms"] - 100.0) < 1e-9
    assert abs(out["r2"] - 1.0) < 1e-9


def test_fit_delay_ignores_non_delay_rows():
    rows = [
        single_row("0ms", 100.0),
        single_row("100ms", 200.0),
        {"group": "loss", "level": "1%", "mean_ms": "9999"},
    ]
    out = mod.fit_delay(rows, 0.0, "t")
    assert out["n_points"] == 2
    assert abs(out["slope_ms_per_ms"] - 1.0) < 1e-9


def test_fit_delay_floor_skips_flat_region():
    # 前段平坦、后段线性：floor 生效后斜率应抬高
    rows = [
        single_row("0ms", 100.0),
        single_row("20ms", 100.0),
        single_row("40ms", 120.0),
        single_row("60ms", 140.0),
        single_row("80ms", 160.0),
    ]
    all_pts = mod.fit_delay(rows, 0.0, "all")
    tail = mod.fit_delay(rows, 30.0, "tail")
    assert all_pts["n_points"] == 5
    assert tail["n_points"] == 3
    assert tail["slope_ms_per_ms"] > all_pts["slope_ms_per_ms"]
    assert abs(tail["slope_ms_per_ms"] - 1.0) < 1e-9
    assert tail["points"].startswith("40:")


def test_back_solve_matches_formula():
    compound = [
        {"tier": "100kbit+40ms+1%loss", "media": "m.mp4", "mean_ms": "5000"},
        {"tier": "150kbit+40ms+1%loss", "media": "m.mp4", "mean_ms": "3000"},
    ]
    out = mod.back_solve(compound)
    assert len(out) == 1
    expected = 2.0 / (1 / 12500 - 1 / 18750) / 1024  # 2 s 差 / 带宽倒数差 -> KiB
    assert abs(out[0]["B_kib"] - round(expected, 1)) < 0.05
    assert out[0]["media"] == "m.mp4"


def test_back_solve_skips_media_missing_tier():
    compound = [
        {"tier": "100kbit+40ms+1%loss", "media": "m.mp4", "mean_ms": "5000"},
        {"tier": "100kbit+40ms+1%loss", "media": "n.mp4", "mean_ms": "6000"},
        {"tier": "150kbit+40ms+1%loss", "media": "n.mp4", "mean_ms": "4000"},
    ]
    out = mod.back_solve(compound)
    assert [r["media"] for r in out] == ["n.mp4"]


def test_back_solve_sorted_ascending():
    compound = [
        {"tier": "100kbit+40ms+1%loss", "media": "big.mp4", "mean_ms": "9000"},
        {"tier": "150kbit+40ms+1%loss", "media": "big.mp4", "mean_ms": "3000"},
        {"tier": "100kbit+40ms+1%loss", "media": "small.mp4", "mean_ms": "4000"},
        {"tier": "150kbit+40ms+1%loss", "media": "small.mp4", "mean_ms": "3000"},
    ]
    out = mod.back_solve(compound)
    assert [r["media"] for r in out] == ["small.mp4", "big.mp4"]


def test_write_csv_unions_header(tmp_path: Path):
    rows = [
        {"kind": "delay_fit_all", "slope_ms_per_ms": 1.5, "r2": 0.93},
        {"kind": "compound_B", "media": "m.mp4", "B_kib": 44.1},
    ]
    path = tmp_path / "summary_fit.csv"
    mod.write_csv(str(path), rows)
    with path.open(encoding="utf-8-sig", newline="") as f:
        got = list(csv.DictReader(f))
    assert list(got[0].keys()) == ["kind", "slope_ms_per_ms", "r2", "media", "B_kib"]
    assert got[0]["media"] == ""
    assert got[1]["r2"] == ""
