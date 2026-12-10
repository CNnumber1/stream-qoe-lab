"""v0.10 batch12_repeat 统计口径的边界测试。

钉住四件事：
1. 分位插值：n=1 退化为自身，n=2 的 P50 为中点，P95 不外推越过 max。
2. 失败行（ok!=True / ttff 空）不进分位，只计入 n_fail。
3. 同一档位跨批次合并统计，`batches` 记录来源，样本数等于各批次之和。
4. 重尾只计数不剔除：>3000ms 的样本仍参与 mean / max。
5. raw 目录为空时不崩，也不写出空 CSV。

对应 `experiments/batch12_repeat/analyze.py`，结论见 `docs/FINDINGS_v0.10.md`。
"""
from __future__ import annotations

import csv
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANALYZE = ROOT / "experiments" / "batch12_repeat" / "analyze.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("analyze_b12", ANALYZE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load_module()

HEADER = ["media", "rep", "ok", "error", "ttff_render_ms",
          "ttff_compositor_ms", "decode_ready_ms", "playing_ms"]


def write_stage(raw: Path, stage: str, values, *, ok_flags=None) -> Path:
    ok_flags = ok_flags or [True] * len(values)
    rows = []
    for i, (v, ok) in enumerate(zip(values, ok_flags), start=1):
        rows.append({
            "media": "h264_200k_8688311915", "rep": i,
            "ok": "True" if ok else "False",
            "error": "" if ok else "page_timeout",
            "ttff_render_ms": "" if v is None else str(v),
            "ttff_compositor_ms": "", "decode_ready_ms": "", "playing_ms": "",
        })
    path = raw / f"{stage}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=HEADER)
        w.writeheader()
        w.writerows(rows)
    return path


def test_pct_interpolation_edges():
    assert mod.pct([5.0], 0.5) == 5.0
    assert mod.pct([1.0, 3.0], 0.5) == 2.0
    assert mod.pct([-2.0, -2.0, -2.0], 0.95) == -2.0
    v = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert mod.pct(v, 0.0) == 1.0
    assert mod.pct(v, 1.0) == 5.0
    assert mod.pct(v, 0.95) <= max(v)


def test_failed_rows_excluded_from_quantiles(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    write_stage(raw, "s_delay_0", [1000.0, 2000.0, None, 3000.0, 4000.0],
                ok_flags=[True, True, False, True, True])
    monkeypatch.setattr(mod, "RAW", str(raw))
    monkeypatch.setattr(mod, "STAGE_MAP", {"s_delay_0": ("delay", "0ms", "r10")})

    rows = mod.build_single_rows(mod.collect_single())
    assert len(rows) == 1
    r = rows[0]
    assert r["n"] == 4 and r["n_fail"] == 1
    assert r["mean_ms"] == 2500.0        # 失败行不拉低均值
    assert r["min_ms"] == 1000.0
    assert r["delta_mean_ms"] == 0.0      # 自身即基线


def test_same_level_merges_batches(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    write_stage(raw, "s_delay_20", [2600.0, 2620.0])
    write_stage(raw, "r30_delay_20", [2640.0, 2660.0, 2680.0])
    monkeypatch.setattr(mod, "RAW", str(raw))
    monkeypatch.setattr(mod, "STAGE_MAP", {
        "s_delay_20": ("delay", "20ms", "r10"),
        "r30_delay_20": ("delay", "20ms", "r30"),
    })

    rows = mod.build_single_rows(mod.collect_single())
    assert len(rows) == 1
    r = rows[0]
    assert r["n"] == 5
    assert r["batches"] == "r10+r30"
    assert r["mean_ms"] == 2640.0


def test_heavy_tail_counted_not_dropped(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    vals = [2600.0, 2610.0, 2620.0, 3299.6]
    write_stage(raw, "s_loss_5", vals)
    monkeypatch.setattr(mod, "RAW", str(raw))
    monkeypatch.setattr(mod, "STAGE_MAP", {"s_loss_5": ("loss", "5%", "r10")})

    r = mod.build_single_rows(mod.collect_single())[0]
    assert r["heavy_tail"] == 1
    assert r["n"] == 4                   # 重尾样本仍在样本里
    assert r["max_ms"] == 3299.6


def test_empty_raw_dir_is_noop(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    monkeypatch.setattr(mod, "RAW", str(raw))
    monkeypatch.setattr(mod, "HERE", str(tmp_path))

    buckets = mod.collect_single()
    assert mod.build_single_rows(buckets) == []
    assert mod.collect_compound() == []
    mod.write_csv(tmp_path / "summary_single.csv", [])
    assert not (tmp_path / "summary_single.csv").exists()


def test_stage_map_covers_all_report_levels():
    levels = {lvl for _, (_, lvl, _) in mod.STAGE_MAP.items()}
    assert {"0ms", "20ms", "50ms", "100ms"} <= levels
    assert {"1%", "2%", "3%", "5%"} <= levels
    assert all(lvl in mod.LEVEL_ORDER for lvl in levels)
    assert set(mod.COMPOUND_STAGES) == {"c100_d40_l1", "c150_d40_l1"}
