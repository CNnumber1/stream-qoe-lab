# -*- coding: utf-8 -*-
"""标准指标覆盖矩阵：哪些指标真的测了、哪些没测、近似为什么不算数。

这张表存在的唯一理由就是防「看起来完整」：把 first_decode_ms 写成 TTFF、
把缺测的 rebuffering_ratio 估一个 0，报告立刻好看，但也就废了。
本测试钉死四件事：
  1) TTFF 必须是「未测」，且它的近似字段必须显式标为不等同；
  2) 播放器缓冲类指标只能是 MODEL_ONLY，不能因为有了模型就升级成 MEASURED；
  3) 三态计数必须自洽，不许出现模棱两可的状态；
  4) 标记为「已测」的字段，在真实批次数据里必须真的有值（否则是文档漂移）。
"""

import sys

import pytest

import analyze


def _by_fragment(fragment: str) -> dict:
    for c in analyze.metric_coverage():
        if fragment.lower() in c["standard"].lower():
            return c
    raise AssertionError(f"覆盖矩阵里找不到包含「{fragment}」的标准指标")


def test_ttff_is_not_measured_and_its_proxy_is_flagged_as_not_equivalent():
    c = _by_fragment("TTFF")
    assert c["status"] == "NOT_MEASURED"
    # 近似字段可以留，但必须明确写成「不等同」，否则会被当成同一个指标引用
    assert c["proxy_field"] == "first_decode_ms"
    assert c["proxy_equivalent"] is False
    assert "显示" in c["missing_reason"]


def test_rebuffering_and_stall_are_model_only_never_measured():
    """有了 player_model 也不等于测了卡顿：状态只能是 MODEL_ONLY，且必须写明假设边界。"""
    for frag in ("rebuffering", "stall"):
        c = _by_fragment(frag)
        assert c["status"] == "MODEL_ONLY", f"{frag} 必须是模型推算，不能是 {c['status']}"
        assert c["proxy_equivalent"] is False
        assert c["proxy_field"]
        assert "模型" in c["missing_reason"] or "模拟" in c["missing_reason"]
        assert c["planned"].strip()


def test_relay_loss_is_measured_but_e2e_loss_still_unmeasured():
    """中继侧丢包率可实测，但不许因此把端到端丢包、码率、抖动一起标成已测。"""
    injected = _by_fragment("packet_loss_pct（中继侧")
    assert injected["status"] == "MEASURED"
    assert injected["proxy_field"] == "relay_effective_loss_pct"

    # 端到端丢包必须留在未测：注入点丢包 ≠ 客户端实际少收的包
    e2e = _by_fragment("e2e_packet_loss")
    assert e2e["status"] == "NOT_MEASURED"
    assert e2e["proxy_equivalent"] is False
    assert "端到端" in e2e["missing_reason"]

    for frag in ("avg_bitrate", "jitter"):
        c = _by_fragment(frag)
        assert c["status"] == "NOT_MEASURED", f"{frag} 不应被标为已测"
        # 未测项必须有原因和计划，空着就等于「忘了」而不是「知道缺」
        assert c["missing_reason"].strip()
        assert c["planned"].strip()


def test_three_states_add_up_and_are_disjoint():
    cov = analyze.metric_coverage()
    measured = [c for c in cov if c["status"] == "MEASURED"]
    modeled = [c for c in cov if c["status"] == "MODEL_ONLY"]
    missing = [c for c in cov if c["status"] == "NOT_MEASURED"]
    assert len(measured) + len(modeled) + len(missing) == len(cov)
    assert measured and modeled and missing
    # 已测项必须指向一个真实字段，且不得留下缺测原因（状态不能混着写）
    for c in measured:
        assert c["proxy_field"]
        assert c["missing_reason"] == ""
    # 模型项必须有字段（否则模型输出没法落到 CSV），且必须写清边界
    for c in modeled:
        assert c["proxy_field"]
        assert c["missing_reason"].strip()


def test_coverage_without_rows_reports_no_batch_counts():
    cov = analyze.metric_coverage()
    assert all(c["non_null"] is None for c in cov)
    assert all(c["observed_in_batch"] is None for c in cov)


def test_markdown_states_gaps_and_has_no_verdict():
    md = analyze.to_coverage_markdown()
    assert "标准指标覆盖矩阵" in md
    assert "未测量" in md
    assert "不等同" in md
    # 模型推算必须自成一节并写明「禁止写成实测」，否则模型值会被当实测引用
    assert "仅模型推算" in md
    assert "MODEL_ONLY" in md
    assert "禁止写成实测" in md
    # 覆盖矩阵只描述测量能力，不得出现合格/达标式判定
    for forbidden in ("PASS", "FAIL", "合格", "不合格", "达标"):
        assert forbidden not in md


def test_coverage_mode_does_not_touch_batch_summaries(tmp_path, monkeypatch):
    monkeypatch.setattr(analyze, "BASE", tmp_path)
    monkeypatch.setattr(analyze, "EXP_ROOT", tmp_path / "experiments")
    (tmp_path / "experiments").mkdir()
    monkeypatch.setattr(sys, "argv", ["analyze.py", "--coverage"])

    assert analyze.main() == 0
    assert (tmp_path / "reports" / "metric_coverage.md").exists()
    # --coverage 是只读派生动作，绝不能顺手改写任何批次的 summary/samples
    assert not list((tmp_path / "experiments").rglob("summary.csv"))
    assert not list((tmp_path / "experiments").rglob("samples.csv"))


def test_batch_flag_required_when_not_in_coverage_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(analyze, "BASE", tmp_path)
    monkeypatch.setattr(analyze, "EXP_ROOT", tmp_path / "experiments")
    monkeypatch.setattr(sys, "argv", ["analyze.py"])
    assert analyze.main() == 2


@pytest.mark.skipif(not (analyze.EXP_ROOT / "batch03_v03").exists(),
                    reason="正式批次不在当前工作副本中")
def test_measured_fields_actually_have_values_in_formal_batch():
    # 覆盖矩阵是「能力」声明，但字段值只能来自真的跑过的批次：
    # TCP 老批次没有 relay_* 字段，若拿它去核对丢包指标就会假报缺口，
    # 所以对中继侧字段单独核对 UDP 批次。
    rows = analyze.load_batch("batch03_v03")
    assert rows
    udp_rows = []
    for batch in ("batch08_udp_seed", "batch07_udp_loss"):
        if (analyze.EXP_ROOT / batch).exists():
            udp_rows = analyze.load_batch(batch)
            break
    for c in analyze.metric_coverage(rows + udp_rows):
        if c["status"] != "MEASURED":
            continue
        pool = udp_rows if c["proxy_field"] == "relay_effective_loss_pct" else rows
        assert pool, f"{c['proxy_field']} 缺少可核对的批次"
        assert c["proxy_field"] in pool[0], f"{c['proxy_field']} 不在 load_batch 输出字段里"
        assert c["non_null"] > 0, f"{c['proxy_field']} 标记已测但批次里全为空"


@pytest.mark.skipif(not (analyze.EXP_ROOT / "batch03_v03").exists(),
                    reason="正式批次不在当前工作副本中")
def test_batch_gap_section_only_reports_measured_but_empty_fields():
    rows = analyze.load_batch("batch03_v03")
    md = analyze.to_coverage_markdown(rows)
    assert "本批次的数据缺口" in md
    gaps = md.split("## 本批次的数据缺口", 1)[1].split("## 与其他文档的关系")[0]
    # 缺口段只允许出现「已测但本批为空」的字段；未测项（如 avg_bitrate、rebuffering_ratio、
    # 端到端丢包）必须留在上方未测表里，不许混进缺口段冒充「测过但这批没跑出来」。
    # 注意 packet_loss 自 v0.6 起已测，在 TCP 老批次里为空属于真实缺口，必须出现在缺口段。
    for unmeasured in ("avg_bitrate", "rebuffering", "e2e_packet_loss", "jitter"):
        assert unmeasured not in gaps
    assert "relay_effective_loss_pct" in gaps
