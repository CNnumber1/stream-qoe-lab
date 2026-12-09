# -*- coding: utf-8 -*-
"""限速器（token bucket）的语义与实测吞吐精度。

为什么先测它：rate_2000 / rate_3500 两个档位的全部结论，都建立在
「代理真的把吞吐压到了 2000/3500 kbps」这个前提上。如果限速器只保证
配置值被写进 proxy_stats.json 的 applied 段，那 rate 档的帧数下降就无法归因到限速本身。

所以这里量的是**实际转发节奏**（拿令牌的时间），不是回读配置。
"""

import asyncio
import time

import pytest

import netem_proxy


async def _drain_async(limiter, total_bytes: int, chunk: int = 65536) -> int:
    """模拟代理 reader 的转发循环：申请额度、拿到多少算多少、直到累计发完。"""
    sent = 0
    while sent < total_bytes:
        n = await limiter.reserve(min(chunk, total_bytes - sent))
        assert 1 <= n <= min(chunk, total_bytes - sent)
        sent += n
    return sent


def test_unlimited_rate_passes_through_without_waiting():
    limiter = netem_proxy.RateLimiter(0)
    assert limiter.rate == 0.0
    assert limiter.cap == 0.0
    t0 = time.monotonic()
    assert asyncio.run(_drain_async(limiter, 10 * 1024 * 1024)) == 10 * 1024 * 1024
    # 不限速档（normal / delay / jitter）不应引入可见的额外时延开销
    assert time.monotonic() - t0 < 0.5


def test_bucket_cap_is_100ms_of_target_rate():
    """桶容量语义：最大瞬时突发 = 100ms 目标流量（v0.2 修复的核心约定）。"""
    limiter = netem_proxy.RateLimiter(2000)          # 250 000 B/s
    assert limiter.rate == pytest.approx(250_000.0)
    assert limiter.cap == pytest.approx(25_000.0)    # 0.1 s × 目标速率
    # 桶必须小于单次读块（64 KiB），否则「部分转发」形同虚设——这正是 v0.1 的缺陷
    assert limiter.cap < 65536


def test_tiny_rate_keeps_min_cap_so_forwarding_never_stalls():
    """极低速率下桶容量有下限，避免「桶容量恒小于单次读块」造成的死锁。"""
    limiter = netem_proxy.RateLimiter(8)             # 1 000 B/s
    assert limiter.cap == netem_proxy.RateLimiter.MIN_CAP
    assert asyncio.run(asyncio.wait_for(_drain_async(limiter, 200), timeout=10)) == 200


def test_measured_throughput_tracks_configured_rate():
    """端到端精度：转发 40 KB 的实际耗时应对应配置速率，而不是更快或更慢。"""
    limiter = netem_proxy.RateLimiter(320)           # 40 000 B/s
    total = 40_000
    t0 = time.monotonic()
    asyncio.run(_drain_async(limiter, total))
    elapsed = time.monotonic() - t0
    measured_bps = total / elapsed
    # 允许 35% 抖动：这是真实 sleep 调度，不是模拟时钟；阈值只用于排除
    # 「完全不限速」（会快一个数量级）和「限成死锁」（会慢一个数量级）两类硬错误
    assert measured_bps == pytest.approx(limiter.rate, rel=0.35)


def test_applied_stats_describe_what_was_actually_applied():
    """proxy_stats.json 的 applied 段必须如实描述能力边界（loss 明确标不支持）。"""
    proxy = netem_proxy.NetemProxy(8555, "127.0.0.1", 8554, 200.0, 50.0, 2000.0)
    applied = proxy.stats["applied"]
    assert applied["delay_ms"] == 200.0
    assert applied["jitter_ms"] == 50.0
    assert applied["rate_kbps"] == 2000.0
    assert applied["rate_bucket_cap_bytes"] == 25000
    assert applied["loss_supported"] is False
    assert applied["loss_pct"] == 0
