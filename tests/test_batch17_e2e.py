# -*- coding: utf-8 -*-
"""batch17 端到端口径的口径不变量测试。

钉住四件事：
1. `pct` 线性插值分位与 batch12 口径一致；
2. `load_stage` 只收 `ok=True` 且 `derived` 两个字段都齐全的样本，`e2e = nav + ttff`；
3. `fit_least_squares` 的斜率/截距/R² 在完全线性数据上精确；
4. `build` 的加权合并：同一 delay 两个 stage 按 n 加权平均，`delay_ms` 升序输出。
"""

import importlib.util
import json
import os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE_PATH = os.path.join(HERE, "..", "experiments", "batch17_endtoend", "analyze_e2e.py")


def _load_module():
    spec = importlib.util.spec_from_file_location("analyze_e2e", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


e2e = _load_module()


def test_pct_linear_interpolation():
    values = [10.0, 20.0, 30.0, 40.0]
    assert e2e.pct(values, 0.0) == 10.0
    assert e2e.pct(values, 0.5) == pytest.approx(25.0)
    assert e2e.pct(values, 0.9) == pytest.approx(37.0)
    assert e2e.pct([], 0.5) != e2e.pct([], 0.5)  # nan


def test_mean_and_stdev():
    assert e2e.mean([1.0, 2.0, 3.0]) == pytest.approx(2.0)
    assert e2e.stdev([1.0, 2.0, 3.0]) == pytest.approx(1.0)


def test_load_stage_filters_and_sums(tmp_path):
    repo = str(tmp_path)
    stage_dir = os.path.join(repo, "experiments", "batch12_repeat", "raw", "json", "s_delay_20")
    os.makedirs(stage_dir)

    def write(name, payload):
        with open(os.path.join(stage_dir, name), "w", encoding="utf-8") as fh:
            json.dump(payload, fh)

    write("1.json", {"ok": True, "derived": {"ttff_render_ms": 2000.0, "nav_to_click_ms": 500.0}})
    write("2.json", {"ok": True, "derived": {"ttff_render_ms": 3000.0, "nav_to_click_ms": 600.0}})
    write("3.json", {"ok": False, "derived": {"ttff_render_ms": 9999.0, "nav_to_click_ms": 9999.0}})
    write("4.json", {"ok": True, "derived": {"ttff_render_ms": None, "nav_to_click_ms": 700.0}})
    write("5.json", {"ok": True, "derived": {"ttff_render_ms": 1000.0}})

    data = e2e.load_stage(repo, "batch12_repeat", "s_delay_20")
    assert data["ttff_render_ms"] == [2000.0, 3000.0]
    assert data["nav_to_click_ms"] == [500.0, 600.0]
    assert data["e2e_ms"] == [2500.0, 3600.0]
    # 扣除 player.html 注入的固定静默（默认 300ms）后的净端到端
    assert data["e2e_net_ms"] == [2200.0, 3300.0]


def test_silence_constant_matches_player_html():
    """PLAYER_SILENCE_MS 必须与 player.html 里 t0 之前那个 setTimeout 的常量一致。

    player.html 一旦改常量，这里会失败，提醒同步 analyze_e2e.py。
    """
    html = os.path.join(HERE, "..", "tools", "render_probe", "player.html")
    with open(html, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    assert "setTimeout(() => {" in text
    silence = int(e2e.PLAYER_SILENCE_MS)
    assert (", %d" % silence) in text, "player.html 里的静默常量与 PLAYER_SILENCE_MS 不一致"


def test_load_stage_missing_dir_returns_empty(tmp_path):
    data = e2e.load_stage(str(tmp_path), "batch12_repeat", "nope")
    assert all(v == [] for v in data.values())


def test_fit_least_squares_exact_line():
    xs = [0.0, 10.0, 20.0, 30.0]
    ys = [100.0 + 2.5 * x for x in xs]
    res = e2e.fit_least_squares(xs, ys)
    assert res["n"] == 4
    assert res["slope"] == pytest.approx(2.5)
    assert res["intercept"] == pytest.approx(100.0)
    assert res["r2"] == pytest.approx(1.0)


def test_fit_least_squares_degenerate():
    res = e2e.fit_least_squares([5.0], [1.0])
    assert res["n"] == 1 and res["slope"] != res["slope"]
    flat = e2e.fit_least_squares([1.0, 1.0], [2.0, 3.0])
    assert flat["slope"] != flat["slope"]


def test_build_weights_duplicate_delay_and_sorts(tmp_path, monkeypatch):
    repo = str(tmp_path)

    def make(batch, stage, ttff, nav):
        d = os.path.join(repo, "experiments", batch, "raw", "json", stage)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "r1.json"), "w", encoding="utf-8") as fh:
            json.dump({"ok": True, "derived": {"ttff_render_ms": ttff, "nav_to_click_ms": nav}}, fh)

    # 故意让 20ms 的两批样本数不同：一批 1 条、另一批 2 条
    make("batch12_repeat", "s_delay_20", 1000.0, 100.0)
    make("batch12_repeat", "r30_delay_20", 2000.0, 300.0)
    with open(os.path.join(repo, "experiments", "batch12_repeat", "raw", "json", "r30_delay_20", "r2.json"),
              "w", encoding="utf-8") as fh:
        json.dump({"ok": True, "derived": {"ttff_render_ms": 2000.0, "nav_to_click_ms": 300.0}}, fh)
    make("batch12_repeat", "s_delay_0", 500.0, 50.0)

    curve, fits = e2e.build(repo)
    delays = [row["delay_ms"] for row in curve]
    assert delays == sorted(delays)

    # 加权合并后 20ms 应为 (1000*1 + 2000*2)/3 = 1666.7，nav (100*1 + 300*2)/3 = 233.3
    ge = [f for f in fits if f["segment"] == "knee_ge30"]
    assert ge == [] or all(f["n"] < 2 for f in ge)  # 只有 0/20ms，≥30 段无点
    allseg = {f["metric"]: f for f in fits if f["segment"] == "all"}
    assert allseg["ttff"]["n"] == 2
    assert allseg["ttff"]["slope"] == pytest.approx((1666.6667 - 500.0) / 20.0, rel=1e-3)
