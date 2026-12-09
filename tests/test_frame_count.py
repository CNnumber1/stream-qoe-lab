# -*- coding: utf-8 -*-
"""解码帧计数一致性：v0.3 的 flush 到底修的是什么，能不能被固定住。

背景：P2 的 frames_decoded / delivery_ratio / steady_fps 全部来自同一个自研 PyAV 采集器。
如果这个计数器系统性少算几帧，25 次实验会得到「极其一致但一致地错」的结果。

这里用仓库内既有素材（media/src_1080p30_10s.mp4，1920x1080@30、300 帧、has_b_frames=True）
对比三条路径：
  - path_legacy_no_flush  ：v0.2 逻辑（跳过 EOF 包、不 flush）
  - path_v03_with_flush   ：v0.3 逻辑（EOF 后显式 flush）
  - path_full_decode      ：PyAV 全量解码（作为内部基准）

素材不入库（.gitignore 忽略 media/*.mp4），缺失时跳过而不是伪造通过。
"""

from pathlib import Path

import pytest

av = pytest.importorskip("av", reason="帧计数校验依赖 PyAV")
verify_decoder = pytest.importorskip("verify_decoder", reason="需要 tools/verify_decoder.py")

SRC_MEDIA = Path(__file__).resolve().parents[1] / "media" / "src_1080p30_10s.mp4"

pytestmark = pytest.mark.skipif(
    not SRC_MEDIA.exists(),
    reason="缺少 media/src_1080p30_10s.mp4（素材不入库，需本地按 media/manifest.json 重建）",
)


def test_flush_recovers_b_frame_tail_frames():
    """v0.3 的总帧数必须等于全量解码帧数；v0.2 逻辑必须可复现地少算。"""
    legacy = verify_decoder.path_legacy_no_flush(SRC_MEDIA)
    v03 = verify_decoder.path_v03_with_flush(SRC_MEDIA)
    full = verify_decoder.path_full_decode(SRC_MEDIA)

    assert full["frames"] > 0
    # 1) 计数口径正确性：v0.3 == 独立的全量解码路径
    assert v03["total"] == full["frames"]
    # 2) 分解自洽：显式解出的帧 + flush 出的尾帧 == 总数
    assert v03["frames"] + v03["flushed"] == v03["total"]
    # 3) 素材确实带 B 帧，因此 flush 是必要的，不是空操作
    assert v03["flushed"] >= 1
    # 4) v0.2 的少算量恰好等于被 flush 掉的尾帧数
    assert legacy["frames"] == v03["frames"]
    assert v03["total"] - legacy["frames"] == v03["flushed"]


def test_frame_count_matches_declared_duration():
    """300 帧 / 30 fps / 10 s 三者必须自洽，防止素材被悄悄替换掉。"""
    container = av.open(str(SRC_MEDIA))
    try:
        stream = container.streams.video[0]
        frames = sum(1 for _ in container.decode(video=0))
        fps = stream.average_rate
    finally:
        container.close()

    assert frames == 300
    assert float(fps) == pytest.approx(30.0)
    assert frames / float(fps) == pytest.approx(10.0, abs=0.1)
