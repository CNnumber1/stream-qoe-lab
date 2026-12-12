"""ABR 沙盒指标口径测试（W4）。

这些测试守的是「指标不能自己发明结论」这几条线：

- 窗口结束时仍在卡顿 → 只能给**下界**（censored），不能当完整卡顿时长；
- 事件乱序/重复 → 要么只认第一次，要么记成孤儿，不能让负时长或假卡顿进指标；
- `stream0=视频 / stream1=音频` 是错的：ffmpeg 给**每档 Representation** 各编一个
  `streamN`，4 档视频时 stream0..stream3 全是视频。这条曾经把整批视频吞吐算成
  `None`，必须由测试锁死；
- 卡顿期间画面没推进，但这些采样点仍挂着「高档」标签，若一并加权会让纯吞吐策略的
  平均码率虚高，所以 playing_only 口径必须真的把 buf=0 的采样剔掉；
- 聚合时失败样本不能混进均值，单样本不能声称中位数有统计意义。
"""

from __future__ import annotations

import pytest

from abr import metrics as m


# ---------------------------------------------------------------- 卡顿配对

def test_pair_stalls_basic_pair():
    evs = [
        {"name": "buffer_empty", "t": 1000.0},
        {"name": "buffer_loaded", "t": 1500.0},
    ]
    stalls, orphans = m.pair_stalls(evs, end_t_ms=5000.0)
    assert orphans == 0
    assert len(stalls) == 1
    assert stalls[0]["duration_ms"] == pytest.approx(500.0)
    assert stalls[0]["censored"] is False


def test_pair_stalls_censored_when_window_ends_mid_stall():
    """窗口在卡顿中结束：只能记下界，且必须标记 censored。"""
    evs = [{"name": "buffer_empty", "t": 2000.0}]
    stalls, orphans = m.pair_stalls(evs, end_t_ms=30000.0)
    assert orphans == 0
    assert stalls[0]["censored"] is True
    assert stalls[0]["duration_ms"] == pytest.approx(28000.0)


def test_pair_stalls_ignores_duplicate_empty():
    """连续两次 buffer_empty 只认第一次，不能把时长翻倍。"""
    evs = [
        {"name": "buffer_empty", "t": 100.0},
        {"name": "buffer_empty", "t": 200.0},
        {"name": "buffer_loaded", "t": 400.0},
    ]
    stalls, _ = m.pair_stalls(evs, end_t_ms=1000.0)
    assert len(stalls) == 1
    assert stalls[0]["duration_ms"] == pytest.approx(300.0)


def test_pair_stalls_orphan_loaded_counted_not_negative():
    """没有起始的 buffer_loaded 记为孤儿，不能产生负时长。"""
    evs = [
        {"name": "buffer_loaded", "t": 50.0},
        {"name": "buffer_empty", "t": 300.0},
        {"name": "buffer_loaded", "t": 500.0},
    ]
    stalls, orphans = m.pair_stalls(evs, end_t_ms=1000.0)
    assert orphans == 1
    assert len(stalls) == 1
    assert stalls[0]["duration_ms"] == pytest.approx(200.0)


def test_pair_stalls_min_gap_filters_short_glitches():
    evs = [
        {"name": "buffer_empty", "t": 100.0},
        {"name": "buffer_loaded", "t": 120.0},   # 20ms，抖动
        {"name": "buffer_empty", "t": 500.0},
        {"name": "buffer_loaded", "t": 900.0},   # 400ms，算一次卡顿
    ]
    stalls, _ = m.pair_stalls(evs, end_t_ms=1000.0, min_gap_ms=100.0)
    assert len(stalls) == 1
    assert stalls[0]["duration_ms"] == pytest.approx(400.0)


def test_pair_stalls_empty_events():
    stalls, orphans = m.pair_stalls([], end_t_ms=1000.0)
    assert stalls == []
    assert orphans == 0


# ---------------------------------------------------------------- 码率加权

LADDER = [
    {"index": 0, "kbps": 400.0},
    {"index": 1, "kbps": 800.0},
    {"index": 2, "kbps": 1600.0},
]


def _samples(rows):
    return [{"t": t, "q": q, "buf": buf, "paused": False} for (t, q, buf) in rows]


def test_avg_bitrate_time_weighted():
    """档 1 停留 1s、档 2 停留 2s：加权为 (800*1 + 1600*2) / 3。"""
    samples = _samples([
        (0.0, 1, 3.0),
        (1000.0, 2, 2.0),
        (3000.0, 2, 1.0),
    ])
    avg = m.avg_bitrate_kbps(samples, LADDER, 0.0, 4000.0)
    assert avg == pytest.approx((800 * 1 + 1600 * 3) / 4, abs=0.2)


def test_avg_bitrate_playing_only_excludes_stalled_samples():
    """卡顿期 buf=0 的采样虽然挂着高档，但不该把平均码率抬上去。

    构造要点：卡顿那段采样挂的档位必须**高于**相邻在播档位，否则剔除前后
    加权结果相同（档位一样），测不出 playing_only 是否真的生效。
    """
    samples = _samples([
        (0.0, 0, 3.0),     # 在播，档 0
        (1000.0, 2, 0.0),  # 卡住，getQualityFor 仍返回高档 2 —— 这些秒不该计入
        (3000.0, 0, 2.0),  # 在播，档 0
    ])
    all_in = m.avg_bitrate_kbps(samples, LADDER, 0.0, 4000.0)
    playing = m.avg_bitrate_kbps(samples, LADDER, 0.0, 4000.0, playing_only=True)
    assert all_in is not None and playing is not None
    assert all_in == pytest.approx((400 * 1 + 1600 * 2 + 400 * 1) / 4, abs=1.0)
    assert playing == pytest.approx(400.0, abs=1.0)
    assert playing < all_in


def test_avg_bitrate_none_without_samples():
    assert m.avg_bitrate_kbps([], LADDER, 0.0, 1000.0) is None


def test_bitrate_weights_only_counts_window():
    samples = _samples([
        (-500.0, 0, 1.0),  # 窗口之前，不计
        (100.0, 1, 1.0),
        (600.0, 1, 1.0),
    ])
    dwell, by_index = m.bitrate_weights(samples, LADDER, 0.0, 1000.0)
    assert set(by_index) == {0, 1, 2}
    assert dwell.get(0) is None or dwell.get(0) == 0
    assert dwell[1] == pytest.approx(900.0 / 1000.0, abs=0.01)


# ---------------------------------------------------------------- 下载统计

def _req(path, byte, t0, t1, status=200):
    return {"path": path, "bytes": byte, "t_start_ms": t0, "t_end_ms": t1, "status": status}


def test_download_stats_stream_index_is_representation_not_media_type():
    """4 档视频时 stream0..stream3 全是视频——不能把 stream1 当音轨剔掉。"""
    reqlog = [
        _req("/media/abr/init-stream1.m4s", 840, 0, 20),
        _req("/media/abr/chunk-stream1-00001.m4s", 200000, 20, 1020),
        _req("/media/abr/chunk-stream3-00002.m4s", 750000, 1100, 4100),
    ]
    st = m.download_stats(reqlog, video_ids=[0, 1, 2, 3])
    assert st["count"] == 2
    assert st["audio_count"] == 0
    assert st["init_video_reqs"] == 1
    assert st["bytes"] == 950000
    # 跨度 = 4100 - 20 = 4.08s
    assert st["kbps"] == pytest.approx(950000 * 8 / 4.08 / 1000, abs=1.0)


def test_download_stats_separates_audio_when_ids_given():
    """有音轨时，音频 Representation 的 id 不在视频集合里，应被单独计数。"""
    reqlog = [
        _req("/media/abr/chunk-stream0-00001.m4s", 100000, 0, 1000),
        _req("/media/abr/chunk-stream4-00001.m4s", 24000, 1010, 1200),
        _req("/media/abr/init-stream4.m4s", 700, 1000, 1005),
    ]
    st = m.download_stats(reqlog, video_ids=[0, 1, 2, 3])
    assert st["count"] == 1
    assert st["audio_count"] == 1
    assert st["audio_bytes"] == 24000
    assert st["init_video_reqs"] == 0
    assert st["init_audio_reqs"] == 1


def test_download_stats_empty_log_is_none_not_zero():
    st = m.download_stats([], video_ids=[0])
    assert st["count"] == 0
    assert st["kbps"] is None
    assert st["mean_download_ms"] is None


def test_download_stats_without_video_ids_treats_all_as_video():
    reqlog = [_req("/media/abr/chunk-stream2-00001.m4s", 1000, 0, 1000)]
    st = m.download_stats(reqlog)
    assert st["count"] == 1
    assert st["audio_count"] == 0


# ---------------------------------------------------------------- 汇总与聚合

def _report(**over):
    base = {
        "ok": True,
        "label": "L1_throughput_r1",
        "strategy": "throughput",
        "dash_version": "4.7.4",
        "abr_requested": "throughput",
        "abr_effective": "abrThroughput",
        "end_t_ms": 5000.0,
        "ladder": LADDER,
        "marks": {"playback_started": 500.0},
        "first_frame": {"t": 700.0},
        "events": [
            {"name": "fragment_loaded", "t": 480.0, "type": "video", "rep": 0, "bytes_hint": 0},
            {"name": "buffer_empty", "t": 2000.0},
            {"name": "buffer_loaded", "t": 2400.0},
            {"name": "quality_change", "t": 1500.0, "q": 1},
        ],
        "samples": [
            {"t": 500.0, "q": 0, "buf": 2.0, "paused": False},
            {"t": 1500.0, "q": 1, "buf": 3.0, "paused": False},
            {"t": 2500.0, "q": 1, "buf": 1.0, "paused": False},
        ],
        "final": {"currentTime": 4.1},
    }
    base.update(over)
    return base


def test_summarize_no_report_reports_error():
    row = m.summarize({}, [])
    assert row["ok"] is False
    assert row["error"] == "no_report"


def test_summarize_core_fields():
    row = m.summarize(_report(), [_req("/media/abr/chunk-stream0-00001.m4s", 1000, 480, 980)],
                      video_ids=[0, 1, 2])
    assert row["ok"] is True
    assert row["startup_render_ms"] == pytest.approx(700.0)
    assert row["stall_count"] == 1
    assert row["stall_total_ms"] == pytest.approx(400.0)
    assert row["quality_changes"] == 1
    assert row["video_frags"] == 1
    assert row["measured_ms"] == pytest.approx(4500.0)
    assert row["abr_effective"] == "abrThroughput"
    # 窗口内没有新事件时不应把卡顿标成 censored
    assert row["stall_censored"] == 0


def test_summarize_marks_uneffective_strategy():
    """回读值与请求值不一致的样本必须一眼可见，否则会拿坏样本做对比。"""
    row = m.summarize(_report(abr_requested="bola", abr_effective="abrDynamic"), [], video_ids=[0])
    assert row["abr_requested"] != row["abr_effective"]


def test_aggregate_skips_failed_rows_and_keeps_missing_as_none():
    rows = [
        {"link": "L1", "strategy": "bola", "ok": True, "avg_bitrate_kbps": 1000.0,
         "download_kbps": None},
        {"link": "L1", "strategy": "bola", "ok": True, "avg_bitrate_kbps": 1100.0,
         "download_kbps": None},
        {"link": "L1", "strategy": "bola", "ok": False, "error": "page_timeout",
         "avg_bitrate_kbps": 99999.0, "download_kbps": None},
    ]
    agg = m.aggregate(rows)
    assert len(agg) == 1
    rec = agg[0]
    assert rec["n_total"] == 3
    assert rec["n_ok"] == 2
    assert rec["errors"] == ["page_timeout"]
    assert rec["avg_bitrate_kbps_mean"] == pytest.approx(1050.0)
    # 全为 None 的指标不能变成 0
    assert rec["download_kbps_mean"] is None


def test_aggregate_single_sample_median_equals_itself():
    rows = [{"link": "L2", "strategy": "dynamic", "ok": True, "stall_total_ms": 300.0}]
    rec = m.aggregate(rows)[0]
    assert rec["stall_total_ms_median"] == pytest.approx(300.0)
    assert rec["stall_total_ms_mean"] == pytest.approx(300.0)
