# -*- coding: utf-8 -*-
"""batch18 nav-timing 拆解的口径不变量测试（v0.15）。

钉住四件事：
1. `linfit` 在完全线性数据上斜率/截距/R² 精确；
2. `rows` 的三段分解：`up = ttfb - requestStart`、`down = load - ttfb`、
   `net_load = up + down`，任一前提字段缺失则对应列为 None 而不是 0；
3. `player.html` 的硬编码起播静默与 `raf2_to_t0_ms` 实测值一致（常量漂移保护）；
4. 入库的 63 条 raw 样本自检：六点各 6 条、`net_load` 六档单调、`nav_to_click` 的
   R² 显著低于 `page_load`（这是 v0.15 结论 2 的回归保护）。
"""

import importlib.util
import json
import os
import re

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..")
MODULE_PATH = os.path.join(REPO, "experiments", "batch18_navtiming", "analyze_nav.py")
RAW_DIR = os.path.join(REPO, "experiments", "batch18_navtiming", "raw")
PLAYER = os.path.join(REPO, "tools", "render_probe", "player.html")


def _load_module():
    spec = importlib.util.spec_from_file_location("analyze_nav", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


nav = _load_module()


# --- 1. 拟合 -------------------------------------------------------------

def test_linfit_exact_on_linear_data():
    slope, intercept, r2 = nav.linfit([0, 20, 40, 60], [10.0, 30.0, 50.0, 70.0])
    assert slope == pytest.approx(1.0)
    assert intercept == pytest.approx(10.0)
    assert r2 == pytest.approx(1.0)


def test_linfit_r2_drops_on_noise():
    _, _, r2 = nav.linfit([0, 20, 40, 60], [10.0, 80.0, 20.0, 70.0])
    assert 0.0 <= r2 < 0.5


# --- 2. 三段分解 ---------------------------------------------------------

def _write(path, payload):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)


def test_breakdown_splits_page_load(tmp_path):
    _write(os.path.join(str(tmp_path), "s_ld_d100__raw_1.json"), {
        "ok": True,
        "derived": {
            "ttff_render_ms": 2790.0,
            "nav_to_click_ms": 700.0,
            "page_load_ms": 371.0,
            "page_ttfb_ms": 265.0,
            "load_to_t0_ms": 325.0,
            "page_nav": {"requestStart": 160.0},
        },
    })
    row = nav.rows(str(tmp_path))[0]
    assert row["req_nav_ms"] == pytest.approx(160.0)
    assert row["up_ms"] == pytest.approx(105.0)
    assert row["down_ms"] == pytest.approx(106.0)
    assert row["net_load_ms"] == pytest.approx(211.0)
    assert row["delay_ms"] == 100
    assert row["probe_ver"] == "v2"
    assert row["e2e_ms"] == pytest.approx(3490.0)


def test_breakdown_none_when_field_missing(tmp_path):
    _write(os.path.join(str(tmp_path), "s_ld_d0__raw_2.json"), {
        "ok": True,
        "derived": {"ttff_render_ms": 2600.0, "nav_to_click_ms": 450.0, "page_load_ms": 92.0},
    })
    row = nav.rows(str(tmp_path))[0]
    assert row["req_nav_ms"] is None
    assert row["up_ms"] is None
    assert row["down_ms"] is None
    assert row["net_load_ms"] is None
    assert row["e2e_ms"] == pytest.approx(3050.0)


def test_breakdown_skips_failed_and_unknown_stage(tmp_path):
    _write(os.path.join(str(tmp_path), "s_ld_d0__raw_3.json"), {"ok": False, "derived": {}})
    _write(os.path.join(str(tmp_path), "s_zzz__raw_4.json"),
           {"ok": True, "derived": {"ttff_render_ms": 1.0, "nav_to_click_ms": 1.0}})
    assert nav.rows(str(tmp_path)) == []


# --- 3. 300ms 常量漂移保护 ----------------------------------------------

def test_silence_constant_matches_player_html():
    html = open(PLAYER, encoding="utf-8").read()
    m = re.search(r"setTimeout\(\s*\(\)\s*=>\s*\{?[^,]*?,\s*(\d+)\s*\)", html)
    assert m, "player.html 里找不到 t0 之前的 setTimeout"
    assert int(m.group(1)) == 300, "起播静默常量变了，FINDINGS_v0.15 §5 的 300.2ms 口径需同步"


def test_raf2_to_t0_is_300_in_all_raw():
    seen = 0
    for name in os.listdir(RAW_DIR):
        if not name.startswith("s_raf_") or not name.endswith(".json"):
            continue
        rec = json.load(open(os.path.join(RAW_DIR, name), encoding="utf-8"))
        if not rec.get("ok"):
            continue
        v = (rec.get("derived") or {}).get("raf2_to_t0_ms")
        assert v == pytest.approx(300.0, abs=1.0), "%s: raf2_to_t0_ms=%r" % (name, v)
        seen += 1
    assert seen == 12, "s_raf_* 应各有 6 条、合计 12 条，实际 %d" % seen


# --- 4. 入库样本自检 ----------------------------------------------------

@pytest.mark.skipif(not os.path.isdir(RAW_DIR), reason="raw 数据未入库")
def test_raw_inventory_and_trends():
    rows = nav.rows()
    # 63 = batch18(a/b/c)；batch18d 的 72 条 s_l12_* 由 tests/test_batch18d_nav.py 负责
    assert len(rows) == 63 + 72
    curve = [r for r in rows if r["probe_ver"] == "v2" and r["stage"].startswith("s_ld_")]
    assert len(curve) == 36
    for stage in ("s_ld_d0", "s_ld_d20", "s_ld_d30", "s_ld_d50", "s_ld_d80", "s_ld_d100"):
        assert len([r for r in curve if r["stage"] == stage]) == 6, stage

    net = [nav.mean([r for r in curve if r["stage"] == s], "net_load_ms")
           for s in ("s_ld_d0", "s_ld_d20", "s_ld_d30", "s_ld_d50", "s_ld_d80", "s_ld_d100")]
    assert net == sorted(net), "net_load 应随 delay 单调上升：%r" % (net,)

    pts_load = [(r["delay_ms"], r["page_load_ms"]) for r in curve if r["page_load_ms"] is not None]
    pts_nav = [(r["delay_ms"], r["nav_to_click_ms"]) for r in curve if r["nav_to_click_ms"] is not None]
    _, _, r2_load = nav.linfit([p[0] for p in pts_load], [p[1] for p in pts_load])
    _, _, r2_nav = nav.linfit([p[0] for p in pts_nav], [p[1] for p in pts_nav])
    assert r2_load > 0.90, "page_load 拟合应干净，实测 R²=%.4f" % r2_load
    assert r2_nav < 0.60, "nav_to_click 拟合应很脏（v0.15 结论 2），实测 R²=%.4f" % r2_nav
