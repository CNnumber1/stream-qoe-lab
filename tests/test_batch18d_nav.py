# -*- coding: utf-8 -*-
"""batch18d（n=12/档）复核的口径不变量测试（v0.15.1）。

batch18c 每档只有 6 次，`page_load_ms` 的 2.828 斜率、`probe_leg_ms` 的负斜率都
建立在 36 条样本上。batch18d 把六点各补到 12 次（共 72 条），本文件钉住复核后的
数值区间，防止数据被替换或分析口径悄悄漂移。

钉住五件事：
1. 72 条样本、六档各 12 条，无 `ok=False`；
2. `page_load_ms` 斜率 2.7 附近、R² > 0.95（结论 3 的可复现性）；
3. `nav_to_click_ms` 全段 R² 仍显著低于 `page_load_ms`，且 >=30ms 段斜率 < 1；
4. `probe_leg_ms` 在 >=30ms 段为强负斜率（与 page_load 上升相抵，结论 2 的定量化）；
5. `raf2_to_t0_ms` 72/72 恒定在 300ms（结论 1 的样本外扩）。
"""

import importlib.util
import json
import os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..")
MODULE_PATH = os.path.join(REPO, "experiments", "batch18_navtiming", "analyze_nav.py")
RAW_DIR = os.path.join(REPO, "experiments", "batch18_navtiming", "raw")

STAGES = ["s_l12_d0", "s_l12_d20", "s_l12_d30", "s_l12_d50", "s_l12_d80", "s_l12_d100"]
REPS_PER_STAGE = 12


def _load_module():
    spec = importlib.util.spec_from_file_location("analyze_nav_b18d", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


nav = _load_module()


def _fit(rows, key, min_delay=0):
    pts = [(r["delay_ms"], r[key]) for r in rows if r[key] is not None and r["delay_ms"] >= min_delay]
    assert len(pts) > 2, "%s 可用样本不足：%d" % (key, len(pts))
    slope, intercept, r2 = nav.linfit([p[0] for p in pts], [p[1] for p in pts])
    return slope, intercept, r2, len(pts)


@pytest.fixture(scope="module")
def curve12():
    rows = nav.rows()
    return [r for r in rows if r["probe_ver"] == "v2" and r["stage"].startswith("s_l12_")]


# --- 1. 样本清单 ---------------------------------------------------------

def test_inventory(curve12):
    assert len(curve12) == len(STAGES) * REPS_PER_STAGE
    for stage in STAGES:
        n = len([r for r in curve12 if r["stage"] == stage])
        assert n == REPS_PER_STAGE, "%s 应有 %d 条，实际 %d" % (stage, REPS_PER_STAGE, n)


def test_no_failed_runs_in_raw():
    seen = 0
    for name in sorted(os.listdir(RAW_DIR)):
        if not name.startswith("s_l12_") or not name.endswith(".json"):
            continue
        rec = json.load(open(os.path.join(RAW_DIR, name), encoding="utf-8"))
        assert rec.get("ok") is True, "%s: 存在失败样本" % name
        assert rec.get("error") in (None, ""), "%s: error=%r" % (name, rec.get("error"))
        seen += 1
    assert seen == len(STAGES) * REPS_PER_STAGE


# --- 2. page_load / net_load 斜率复核 ------------------------------------

def test_page_load_slope_reproduced(curve12):
    slope, _, r2, n = _fit(curve12, "page_load_ms")
    assert n == 72
    assert 2.5 < slope < 3.0, "page_load 斜率应在 2.7 附近（batch18c 为 2.828），实测 %.3f" % slope
    assert r2 > 0.95, "page_load 拟合应干净，实测 R²=%.4f" % r2


def test_net_load_slope_reproduced(curve12):
    slope, _, r2, _ = _fit(curve12, "net_load_ms")
    assert 1.6 < slope < 2.1, "net_load 应≈2×delay（v0.13 抓包口径），实测 %.3f" % slope
    assert r2 > 0.95, "net_load 拟合应干净，实测 R²=%.4f" % r2


def test_page_load_is_cleaner_than_nav_to_click(curve12):
    _, _, r2_load, _ = _fit(curve12, "page_load_ms")
    _, _, r2_nav, _ = _fit(curve12, "nav_to_click_ms")
    assert r2_nav < 0.60, "nav_to_click 拟合应很脏（结论 2），实测 R²=%.4f" % r2_nav
    assert r2_load - r2_nav > 0.35, "两者 R² 差距应显著：load=%.3f nav=%.3f" % (r2_load, r2_nav)


# --- 3. 「平台」假象的定量化：>=30ms 段两者反向 -------------------------

def test_nav_to_click_plateau_above_30ms(curve12):
    slope, _, _, n = _fit(curve12, "nav_to_click_ms", min_delay=30)
    assert n == 48
    assert slope < 1.0, ">=30ms 段 nav_to_click 应近乎不动，实测斜率 %.3f" % slope


def test_probe_leg_falls_while_page_load_rises(curve12):
    sl_probe, _, r2_probe, _ = _fit(curve12, "probe_leg_ms", min_delay=30)
    sl_load, _, _, _ = _fit(curve12, "page_load_ms", min_delay=30)
    assert sl_probe < -1.5, ">=30ms 段 probe_leg 应明显下降，实测 %.3f" % sl_probe
    assert sl_load > 2.0, ">=30ms 段 page_load 应明显上升，实测 %.3f" % sl_load
    assert r2_probe > 0.80, "probe_leg 的下降应是稳定趋势而非噪声，实测 R²=%.4f" % r2_probe


# --- 4. e2e 斜率在 >=30ms 段复现 v0.14 的 1.99 --------------------------

def test_e2e_slope_above_30ms_matches_v014(curve12):
    slope, _, _, n = _fit(curve12, "e2e_ms", min_delay=30)
    assert n == 48
    assert 1.6 < slope < 2.4, "e2e 在 >=30ms 段应≈1.99（v0.14），实测 %.3f" % slope


# --- 5. 300ms 静默：样本外扩 ---------------------------------------------

def test_raf2_to_t0_constant_across_72(curve12):
    """300ms 静默不随延迟变化，但允许偶发 +10ms 级投递延后。

    batch18b 的 12 条全部落在 300.1~300.3，v0.15 据此写成「方差 0.1ms」。扩到
    72 条后出现 1 条 310.7（s_l12_d30，+10.6ms），故 v0.15.1 把口径改为
    「标称 300ms、71/72 在 ±1ms 内、偶发 +10ms 级延后」，不再宣称零抖动。
    """
    assert len(curve12) == 72
    vals = [r["raf2_to_t0_ms"] for r in curve12 if r["raf2_to_t0_ms"] is not None]
    assert len(vals) == 72
    tight = sum(1 for v in vals if abs(v - 300.0) <= 1.0)
    assert tight >= 70, "应绝大多数落在 300±1ms，实测 %d/72" % tight
    assert max(vals) < 315.0, "偶发延后不应超过半帧量级，实测 max=%.1f" % max(vals)
    # 与 delay 无关：斜率应≈0
    pts = [(r["delay_ms"], r["raf2_to_t0_ms"]) for r in curve12 if r["raf2_to_t0_ms"] is not None]
    slope, _, _ = nav.linfit([p[0] for p in pts], [p[1] for p in pts])
    assert abs(slope) < 0.05, "300ms 静默不应随延迟变化，实测斜率 %.4f ms/ms" % slope
