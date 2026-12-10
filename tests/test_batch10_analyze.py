"""v0.8 batch10_extend 台阶分析的边界测试。

钉住四件事：
1. `solve_b` 的 KiB 换算正确：用已知 B 造 `t = B/bw` 数据，能原样还原 B。
2. `estimate_block` 不做硬编码：给 1/2/3 台阶的合成 B，能还原 block≈32、offset≈1。
3. 不插值兜底：只有单一限速档的素材不得进台阶表（反解需要两档）。
4. 非 ok 样本（debug / failed）不参与均值与台阶。

对应 `experiments/batch10_extend/analyze_b10.py`，结论见 `docs/FINDINGS_v0.8.md`。
"""
from __future__ import annotations

import csv
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ANALYZE = ROOT / "experiments" / "batch10_extend" / "analyze_b10.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("analyze_b10", ANALYZE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load_module()

HEADER = ["source_batch", "group", "media", "kbps_limit", "rep", "ok", "error",
          "ttff_render_ms", "ttff_compositor_ms", "decode_ready_ms", "playing_ms",
          "first_kf_bytes", "media_bytes", "quality_flag"]


def kib_per_s(kbps: int) -> float:
    return kbps * 1000 / 8 / 1024


def ttff_of(b_kib: float, kbps: int, c_s: float = 0.0) -> float:
    return (b_kib / kib_per_s(kbps) + c_s) * 1000


def write_samples(path: Path, rows: list[dict]) -> Path:
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=HEADER)
        w.writeheader()
        w.writerows(rows)
    return path


def synth(media: str, kbps: int, b_kib: float, *, flag: str = "ok",
          group: str = "main", c_s: float = 0.0, kf: int = 4000) -> dict:
    ok = flag in ("ok", "debug")
    return {
        "source_batch": "b10_test", "group": group, "media": media,
        "kbps_limit": kbps, "rep": 1, "ok": str(ok).lower(),
        "error": "" if ok else "server_port_timeout",
        "ttff_render_ms": f"{ttff_of(b_kib, kbps, c_s):.1f}" if ok else "",
        "ttff_compositor_ms": f"{ttff_of(b_kib, kbps, c_s) - 5:.1f}" if ok else "",
        "decode_ready_ms": "", "playing_ms": "",
        "first_kf_bytes": kf, "media_bytes": 300000, "quality_flag": flag,
    }


# ---------- 1. solve_b 的 KiB 换算 ----------

@pytest.mark.parametrize("b_kib", [33.0, 64.0, 97.0, 128.0])
def test_solve_b_recovers_kib(b_kib: float) -> None:
    """t = B/bw 造数据，反解必须还原 B（KiB），且不带十进制 KB 的 2.4% 偏差。"""
    d = {100: ttff_of(b_kib, 100), 150: ttff_of(b_kib, 150)}
    got = mod.solve_b(d, 100, 150)
    assert got == pytest.approx(b_kib, abs=0.05)


def test_solve_b_offsets_cancel() -> None:
    """固定开销 c 在两档相减中抵消，不影响反解结果。"""
    d = {100: ttff_of(64.0, 100, c_s=0.3), 150: ttff_of(64.0, 150, c_s=0.3)}
    assert mod.solve_b(d, 100, 150) == pytest.approx(64.0, abs=0.05)


def test_solve_b_requires_two_bands() -> None:
    """缺档、同档都不反解，避免拿单点硬编一个数出来。"""
    assert mod.solve_b({100: 2000.0}, 100, 150) is None
    assert mod.solve_b({100: 2000.0}, 100, 100) is None


# ---------- 2. estimate_block 不硬编码 ----------

def test_estimate_block_recovers_fit() -> None:
    bs = [33.0, 33.1, 64.0, 64.2, 97.0, 128.5, 193.0]
    block, offset = mod.estimate_block(bs)
    assert block == pytest.approx(32.0, abs=1.2)
    assert offset == pytest.approx(1.0, abs=1.5)


def test_estimate_block_single_step_degenerate() -> None:
    """全在同一台阶时退化：block 不为 0、不出 NaN，且 n 恒为 1。"""
    bs = [33.0, 33.1, 33.2]
    block, offset = mod.estimate_block(bs)
    assert block > 0
    ns = [max(1, round((b - offset) / block)) for b in bs]
    assert ns == [1, 1, 1]


# ---------- 3./4. 端到端：过滤与台阶归属 ----------

def test_end_to_end_steps_and_filters(tmp_path: Path) -> None:
    rows = []
    # 三个正常台阶
    rows += [synth("a.mp4", 100, 33.0), synth("a.mp4", 150, 33.0)]
    rows += [synth("b.mp4", 100, 64.0), synth("b.mp4", 150, 64.0)]
    rows += [synth("c.mp4", 100, 97.0), synth("c.mp4", 150, 97.0)]
    # 只有单档 —— 不得进台阶表
    rows.append(synth("solo.mp4", 100, 64.0))
    # debug 与 failed —— 不得进均值
    rows += [synth("d.mp4", 100, 33.0, flag="debug"), synth("d.mp4", 150, 33.0, flag="debug")]
    rows += [synth("e.mp4", 100, 33.0, flag="failed"), synth("e.mp4", 150, 33.0, flag="failed")]
    # 均值不被异常值带偏：a.mp4 再补一个同值重复样本
    rows.append(synth("a.mp4", 100, 33.0))

    samples = write_samples(tmp_path / "samples.csv", rows)
    out = tmp_path / "out"
    subprocess.run(
        [sys.executable, str(ANALYZE), "--samples", str(samples), "--out-dir", str(out)],
        check=True, capture_output=True,
    )

    mk = {(r["media"], int(r["kbps_limit"])): r
          for r in csv.DictReader((out / "summary_media_kbps.csv").open(encoding="utf-8-sig"))}
    assert ("d.mp4", 100) not in mk, "debug 样本不该进均值表"
    assert ("e.mp4", 100) not in mk, "failed 样本不该进均值表"
    assert mk[("a.mp4", 100)]["n"] == "2", "同素材重复样本应合并计数"

    steps = {r["media"]: r
             for r in csv.DictReader((out / "summary_steps.csv").open(encoding="utf-8-sig"))}
    assert "solo.mp4" not in steps, "单档素材不该进台阶表（不插值兜底）"
    assert int(steps["a.mp4"]["n_step"]) == 1
    assert int(steps["b.mp4"]["n_step"]) == 2
    assert int(steps["c.mp4"]["n_step"]) == 3

    for r in steps.values():
        assert float(r["residual_kib"]) == pytest.approx(
            float(r["B_kib"]) - float(r["fit_kib"]), abs=0.02)
        assert r["group"] == "main"


def test_consistency_spread_zero_on_synthetic(tmp_path: Path) -> None:
    """带宽无关性合成数据：各带宽对反解同一个 B，spread 应为 0。"""
    rows = []
    for kbps in (100, 150, 200):
        rows.append(synth("x.mp4", kbps, 64.0))
    samples = write_samples(tmp_path / "s.csv", rows)
    out = tmp_path / "o"
    subprocess.run(
        [sys.executable, str(ANALYZE), "--samples", str(samples), "--out-dir", str(out),
         "--band-pairs", "100:150,150:200"],
        check=True, capture_output=True,
    )
    cons = list(csv.DictReader((out / "summary_consistency.csv").open(encoding="utf-8-sig")))
    assert len(cons) == 1
    assert float(cons[0]["spread_pct"]) < 0.5
