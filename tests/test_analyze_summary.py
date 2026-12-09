# -*- coding: utf-8 -*-
"""批次汇统计口径不变量：指标怎么算、缺字段怎么退、边界怎么写。

analyze.py 是唯一把原始 metrics.json 变成对外数字的地方，
一旦口径漂移（比如把 steady_fps 换回「用采集时长倒推」），
summary.md 里的数字仍然「看起来对」，但解释力就没了。
本测试把口径钉死，不做数值美观化。
"""

import json

import pytest

import analyze


def _write_metrics(batch_dir, exp_id, profile, seq, *, frames_total=900,
                   duration=30.0, fps=30, first_dec=1500.0, t_conn=800.0,
                   t_pkt=832.0, status="ok", frames_flushed=2,
                   collector_version="v0.3", server_discard=0,
                   frames_decoded=None) -> None:
    exp_dir = batch_dir / exp_id
    exp_dir.mkdir(parents=True, exist_ok=True)
    if frames_decoded is None:
        frames_decoded = (frames_total - frames_flushed) if frames_total is not None else 898
    metrics = {
        "exp_id": exp_id,
        "profile": profile,
        "seq": seq,
        "client_start_offset_ms": 2000.0,
        "client": {
            "status": status,
            "frames_decoded": frames_decoded,
            "frames_flushed": frames_flushed,
            "frames_total": frames_total,
            "t0_to_connect_ms": t_conn,
            "t0_to_first_packet_ms": t_pkt,
            "t0_to_first_decoded_frame_ms": first_dec,
            "collector_version": collector_version,
            "window_fps": 31.8,
        },
        "config": {"client_duration_s": duration, "network_observed": {"bytes_s2c": 12345}},
        "media": {"fps": fps},
        "server_side": {"reader_too_slow_frames_total": server_discard},
    }
    if frames_total is None:
        metrics["client"].pop("frames_total")
    (exp_dir / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")


@pytest.fixture()
def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(analyze, "EXP_ROOT", tmp_path)
    return tmp_path / "batch_test"


def test_row_metrics_follow_declared_definitions(batch):
    _write_metrics(batch, "exp_a_normal_01", "normal", 1)
    rows = analyze.load_batch("batch_test")
    assert len(rows) == 1
    r = rows[0]

    # delivery_ratio = 解码帧数 / (采集时长 × 源帧率)
    assert r["nominal_frames"] == pytest.approx(900.0)
    assert r["delivery_ratio"] == pytest.approx(1.0)
    # steady_fps 剔除首帧启动延迟，不等于 delivery_ratio × fps
    assert r["steady_fps"] == pytest.approx(900 / 28.5, abs=0.01)
    # 首帧三段拆解必须能加回总量
    assert r["seg_session_setup_ms"] == pytest.approx(800.0)
    assert r["seg_connect_to_packet_ms"] == pytest.approx(32.0)
    assert r["seg_packet_to_frame_ms"] == pytest.approx(668.0)
    assert (r["seg_session_setup_ms"] + r["seg_connect_to_packet_ms"]
            + r["seg_packet_to_frame_ms"]) == pytest.approx(r["first_decode_ms"])


def test_frames_total_preferred_and_legacy_fallback_marked(batch):
    _write_metrics(batch, "exp_a_normal_01", "normal", 1, frames_total=900)
    _write_metrics(batch, "exp_b_normal_02", "normal", 2, frames_total=None,
                   collector_version=None)
    rows = {r["exp_id"]: r for r in analyze.load_batch("batch_test")}

    assert rows["exp_a_normal_01"]["frames_decoded"] == 900          # 优先 flush 后总帧数
    assert rows["exp_a_normal_01"]["collector_version"] == "v0.3"
    # 旧批次没有 frames_total 时回退到 frames_decoded，并且必须留下口径标识
    assert rows["exp_b_normal_02"]["frames_decoded"] == 898
    assert rows["exp_b_normal_02"]["collector_version"] == "v0.2(legacy)"


def test_failed_runs_are_excluded_not_silently_averaged(batch):
    _write_metrics(batch, "exp_a_normal_01", "normal", 1)
    _write_metrics(batch, "exp_b_normal_02", "normal", 2, status="failed")
    rows = analyze.load_batch("batch_test")
    assert len(rows) == 1
    assert rows[0]["exp_id"] == "exp_a_normal_01"


def test_aggregate_ordering_and_spread(batch):
    _write_metrics(batch, "exp_a_rate_01", "rate_2000", 1, frames_total=600, first_dec=2000.0)
    _write_metrics(batch, "exp_b_normal_01", "normal", 1, frames_total=900)
    _write_metrics(batch, "exp_c_normal_02", "normal", 2, frames_total=890)
    _write_metrics(batch, "exp_d_delay_01", "delay_200", 1, frames_total=880, first_dec=3000.0)

    summary = analyze.aggregate(analyze.load_batch("batch_test"))
    # 输出顺序按 PROFILE_ORDER，"档位混排"会让报告读者误读趋势
    assert [s["profile"] for s in summary] == ["normal", "delay_200", "rate_2000"]

    normal = summary[0]
    assert normal["n"] == 2
    assert normal["frames_decoded_mean"] == pytest.approx(895.0)
    assert normal["frames_decoded_min"] == 890
    assert normal["frames_decoded_max"] == 900
    assert normal["frames_decoded_range"] == 10
    assert normal["frames_decoded_sd"] == pytest.approx(7.071, abs=0.001)

    # 单样本档位 sd 记 0 而不是 None：避免报表出现空单元格被误读成"没有这项测量"
    assert summary[1]["first_decode_ms_sd"] == 0.0


def test_markdown_states_boundaries_and_has_no_verdict(batch):
    _write_metrics(batch, "exp_a_normal_01", "normal", 1)
    md = analyze.to_markdown(analyze.aggregate(analyze.load_batch("batch_test")))

    assert "首帧延迟三段拆解" in md
    assert "口径与边界" in md
    # 边界声明必须留在报告里，而不是只写在代码注释里
    assert "不是 MOS" in md
    assert "用户可见首帧尚未采集" in md
    # 本工具只做测量与聚合，不得输出好坏判定
    for forbidden in ("PASS", "FAIL", "合格", "不合格", "达标"):
        assert forbidden not in md
