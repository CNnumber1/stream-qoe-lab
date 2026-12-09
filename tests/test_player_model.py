# -*- coding: utf-8 -*-
"""播放器缓冲模型的边界测试。

被测的是"模型算得对不对"，不是"真实播放器卡不卡"——
后者需要显示侧证据，本仓库还没有。所以这里刻意钉住两件事：
  1) 输入平稳时不许凭空造出卡顿（否则模型会把网络问题夸大成体验问题）；
  2) 输入断流时不许把卡顿吞掉（否则 rebuffering_ratio 就是装饰数字）。
"""

import json

import pytest

import player_model as pm

FPS = 30.0
FRAME_MS = 1000.0 / FPS


def steady(n=300, start_ms=0.0, fps=FPS):
    """理想流：到达时刻与 PTS 完全同步。"""
    step = 1000.0 / fps
    return [(start_ms + i * step, (i * step) / 1000.0) for i in range(n)]


def test_steady_stream_creates_no_stall():
    out = pm.simulate_playback(steady(), startup_buffer_ms=1000.0)
    assert out["measurement_status"] == "MODEL_ONLY"
    assert out["stall_count"] == 0
    assert out["stall_total_ms"] == 0.0
    assert out["rebuffering_ratio"] == 0.0
    # 起播延迟约等于起播缓冲阈值：攒满 1s 才开始播
    assert 1000.0 <= out["startup_delay_ms"] <= 1000.0 + 2 * FRAME_MS
    # 平稳流下缓冲水位应稳定在阈值附近，不掉到 0
    assert out["buffer_min_ms"] >= 900.0


def test_gap_beyond_buffer_is_counted_as_one_stall():
    ev = steady(n=300)
    # 第 100 帧后断流 800ms：帧晚到，但媒体时间照常推进
    cut = 100
    shifted = []
    for i, (a, p) in enumerate(ev):
        shifted.append((a + (800.0 if i > cut else 0.0), p))

    out = pm.simulate_playback(shifted, startup_buffer_ms=100.0)
    assert out["stall_count"] == 1, "断流一次只能记一次卡顿，不能按帧累加"
    assert 0 < out["stall_total_ms"] < 800.0, "缺水时长要小于断流时长（缓冲吸收了一部分）"
    assert out["rebuffering_ratio"] > 0


def test_buffer_absorbs_short_gap():
    """断流没超过缓冲水位就不该算卡顿——这是模型的物理意义。"""
    ev = steady(n=300)
    shifted = [(a + (300.0 if i > 100 else 0.0), p) for i, (a, p) in enumerate(ev)]
    out = pm.simulate_playback(shifted, startup_buffer_ms=1000.0)
    assert out["stall_count"] == 0
    assert out["rebuffering_ratio"] == 0.0


def test_startup_buffer_never_filled_is_not_measured():
    out = pm.simulate_playback(steady(n=60), startup_buffer_ms=10000.0)
    assert out["measurement_status"] == "NOT_MEASURED"
    assert out["rebuffering_ratio"] is None
    assert out["observed_media_span_ms"] > 0
    assert "起播" in out["missing_reason"]


def test_too_few_frames_is_not_measured():
    for events in ([], [(0.0, 0.0)]):
        out = pm.simulate_playback(events)
        assert out["measurement_status"] == "NOT_MEASURED"
        assert out["stall_count"] is None


def test_slow_playback_keeps_more_buffer():
    fast = pm.simulate_playback(steady(), startup_buffer_ms=500.0, play_rate=1.0)
    slow = pm.simulate_playback(steady(), startup_buffer_ms=500.0, play_rate=0.5)
    assert slow["buffer_mean_ms"] > fast["buffer_mean_ms"]
    assert slow["stall_count"] <= fast["stall_count"]


def test_result_never_claims_to_be_a_real_measurement():
    out = pm.simulate_playback(steady(), startup_buffer_ms=500.0)
    assert out["measurement_status"] == "MODEL_ONLY"
    assert out["missing_reason"], "模型值必须自带『这不是实测』的说明"
    assert "实测" in out["missing_reason"]


def test_load_frame_trace_returns_empty_when_batch_has_no_trace(tmp_path):
    assert pm.load_frame_trace(tmp_path / "frames.csv") == []


# ---------------------------------------------------------------- 窗口尾部缺口
#
# 重度拥塞档（2Mbps 限速）20s 窗口只送到 8s 媒体时间，真实播放器后面 12s 是黑屏。
# 模型若只算到"最后一帧到达"为止，就会得出"2Mbps 比 3.5Mbps 还顺"的荒谬结论。

def test_tail_gap_counts_as_stall_only_when_window_is_given():
    # 60 帧 = 2s 媒体，窗口给到 20s，尾部 18s 都缺数据
    events = steady(n=60, start_ms=1000.0)
    no_win = pm.simulate_playback(events, startup_buffer_ms=500.0)
    with_win = pm.simulate_playback(events, startup_buffer_ms=500.0, window_ms=21000.0)

    assert no_win["tail_stall_ms"] == 0.0
    assert with_win["tail_stall_ms"] > 15000.0
    assert with_win["stall_total_ms"] > no_win["stall_total_ms"]
    assert with_win["rebuffering_ratio"] > no_win["rebuffering_ratio"]


def test_tail_gap_does_not_double_count_when_stream_kept_up():
    # 帧一直送到窗口结束：尾部没有缺口，两个口径必须一致
    events = steady(n=600, start_ms=1000.0)  # 20s 媒体
    no_win = pm.simulate_playback(events, startup_buffer_ms=1000.0)
    with_win = pm.simulate_playback(events, startup_buffer_ms=1000.0, window_ms=events[-1][0])
    assert with_win["tail_stall_ms"] == 0.0
    assert with_win["stall_total_ms"] == no_win["stall_total_ms"]


def test_load_frame_trace_reads_collector_output(tmp_path):
    p = tmp_path / "frames.csv"
    p.write_text(
        "frame_index,arrival_ms,pts_s\r\n0,1100.5,0.0\r\n1,1133.4,0.0333\r\n",
        encoding="utf-8",
    )
    got = pm.load_frame_trace(p)
    assert got == [(1100.5, 0.0), (1133.4, 0.0333)]


# ---------------------------------------------------------------- 与 analyze 的接线
#
# 模型本身算得对，不等于批次分析用得上。这两个测试钉住接线：
# 有轨迹时必须出模型值；没有轨迹时必须留空（None），而不是 0。

def _make_batch(root, with_trace: bool) -> None:
    exp = root / "experiments" / "b_test" / "exp_1"
    exp.mkdir(parents=True)
    client = {
        "status": "ok",
        "frames_decoded": 60,
        "frames_total": 60,
        "frames_flushed": 0,
        "t0_to_connect_ms": 10.0,
        "t0_to_first_packet_ms": 20.0,
        "t0_to_first_decoded_frame_ms": 1100.0,
        "window_fps": 30.0,
        "collector_version": "v0.4" if with_trace else "v0.3",
        "frame_trace": {"rows": 60 if with_trace else 0,
                        "path": "frames.csv" if with_trace else None},
    }
    payload = {
        "exp_id": "exp_1", "profile": "normal", "seq": 1,
        "client": client,
        "config": {"client_duration_s": 2.0},
        "media": {"fps": 30},
        "server_side": {},
        "client_start_offset_ms": 2000.0,
    }
    (exp / "metrics.json").write_text(json.dumps(payload), encoding="utf-8")
    if with_trace:
        lines = ["frame_index,arrival_ms,pts_s"]
        for i in range(60):
            lines.append(f"{i},{1000.0 + i * FRAME_MS:.3f},{(i * FRAME_MS) / 1000.0:.6f}")
        (exp / "frames.csv").write_text("\n".join(lines), encoding="utf-8")


def test_analyze_reports_model_values_when_trace_exists(tmp_path, monkeypatch):
    import analyze

    _make_batch(tmp_path, with_trace=True)
    monkeypatch.setattr(analyze, "EXP_ROOT", tmp_path / "experiments")
    rows = analyze.load_batch("b_test")
    assert len(rows) == 1
    assert rows[0]["playback_status"] == "MODEL_ONLY"
    assert rows[0]["stall_count"] is not None
    assert rows[0]["rebuffering_ratio"] is not None
    assert rows[0]["frame_trace_rows"] == 60


def test_analyze_leaves_model_columns_empty_without_trace(tmp_path, monkeypatch):
    import analyze

    _make_batch(tmp_path, with_trace=False)
    monkeypatch.setattr(analyze, "EXP_ROOT", tmp_path / "experiments")
    rows = analyze.load_batch("b_test")
    assert rows[0]["playback_status"] == "NOT_MEASURED"
    # 无轨迹时必须留空。写成 0 会被下游读成「测到没有卡顿」，比缺测更糟
    assert rows[0]["stall_count"] is None
    assert rows[0]["rebuffering_ratio"] is None
    assert rows[0]["startup_delay_ms"] is None
