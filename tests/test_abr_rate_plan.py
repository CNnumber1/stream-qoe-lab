"""带宽时间表下的令牌桶回归测试（W4）。

守的是一个真实踩过的坑：服务端按 16KiB 分块发送分片，令牌桶容量 = 0.2s 带宽。
当带宽时间表在某块**发送途中**把速率从 2500kbps 降到 600kbps 时，桶容量会从
62500 字节缩到 15000 字节。如果块大小只在进入 `take()` 时按旧容量截断一次，
之后 n=16384 就永远大于 tokens 的上限 15000，该块既不返回也不报错，服务端线程
直接死在里面。

外在表现极具迷惑性：播放到降速点就永久卡住、服务端请求日志里**降速后一条请求
都没有**（因为那条响应从未写完，日志在响应后落盘），而 W4 恰恰要靠「降速后的
档位选择差异」来区分 BOLA 与纯吞吐策略，这个 bug 会把三策略的差异全部抹平。

所以这里用独立线程 + join 超时来断言「必须返回」，绝不能让测试自己挂死。
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SANDBOX = ROOT / "tools" / "abr_sandbox"
if str(_SANDBOX) not in sys.path:
    sys.path.insert(0, str(_SANDBOX))

import abr_server as srv  # noqa: E402


def _run_in_thread(fn, timeout_s=5.0):
    done = []

    def _wrap():
        fn()
        done.append(True)

    th = threading.Thread(target=_wrap, daemon=True)
    th.start()
    th.join(timeout_s)
    return th.is_alive(), bool(done)


def test_cap_shrink_mid_block_does_not_deadlock():
    """降速发生在块发送途中：take 必须完成，不能永久阻塞。"""
    rate = srv.GlobalRate(2500, plan=[(0.2, 600)])
    # 先把令牌打空，确保下一次 take 一定会进入等待循环
    rate.take(20000)
    time.sleep(0.25)  # 越过 plan 切换点，此时 cap 已缩到 15000 字节
    stuck, ok = _run_in_thread(lambda: rate.take(16384), timeout_s=5.0)
    assert not stuck, "take() 在 cap 缩小后仍未返回——降速后播放会永久卡住"
    assert ok


def test_cap_tracks_new_rate_after_switch():
    rate = srv.GlobalRate(2500, plan=[(0.1, 600)])
    rate.take(8000)
    time.sleep(0.15)
    rate.take(8000)
    # 600kbps = 75000 B/s，桶容量 0.2s = 15000 B
    assert rate.cap == pytest.approx(15000.0, rel=0.02)
    assert rate.changes, "切换点必须留痕，否则事后无法核对实验条件"
    assert rate.changes[-1]["to_kbps"] == pytest.approx(600.0, rel=0.01)


def test_zero_rate_in_plan_releases_instead_of_hanging():
    """计划里写 0kbps 时的兜底：宁可放行也不能卡死或除零。"""
    rate = srv.GlobalRate(2500, plan=[(0.05, 0)])
    time.sleep(0.1)
    stuck, _ = _run_in_thread(lambda: rate.take(16384), timeout_s=3.0)
    assert not stuck


def test_take_blocks_roughly_at_nominal_rate():
    """限速器精度：600kbps 下取 15KB 应约 0.2s（0.2s 桶容量），不是瞬时也不是数秒。"""
    rate = srv.GlobalRate(600)
    rate.take(15000)  # 先把初始满桶消耗掉
    t0 = time.perf_counter()
    rate.take(15000)
    dt = time.perf_counter() - t0
    assert 0.10 <= dt <= 0.45, f"限速偏差过大：{dt:.3f}s"
