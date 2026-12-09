# -*- coding: utf-8 -*-
"""播放器缓冲模型：把「帧到达序列」推成「起播延迟 / 卡顿次数 / 重缓冲占比」。

为什么需要这一层，而不是继续数帧数
------------------------------------
解码器解出 590/600 帧，不等于用户看到 20 秒的画面。真实播放器有缓冲：
帧来得早，进缓冲区等着；缓冲区被抽空，画面就停住（stall），Duration 一分不少，
但用户看到的是"卡了"。

所以 `rebuffering_ratio`、`stall_count` 这两个 JD 里高频出现的指标，
**无法**由帧数反推——需要"媒体时间 vs 播放时钟"的对照。本模块就是在做这件事。

模型是什么、不是什么
--------------------
- 是：给定帧到达时间与媒体时间戳（PTS），按**恒定播放速率**推进播放时钟，
  播放位置不得超前于"已到达的最大 PTS"，两者之差即缓冲区水位；
  播放时钟因缺水不得前进的那段时间就是 stall。
- 不是：真实播放器的实测。真实播放器有解码前缓冲、渲染队列、vsync 对齐、
  音频时钟主导（A/V sync）、自适应码率切换等行为，本模型一概不含。

因此本模块输出的 `measurement_status` 一律是 `MODEL_ONLY`，
不得写成"实测卡顿"，也不得与 `docs/MEASUREMENT_TRUST_MATRIX.md` 里的
独立验证证据混为一谈。它是**上界乐观估计**：真实播放器只会更卡，不会更顺。

输入契约
--------
`events` 为 `(arrival_ms, pts_s)` 序列：
  arrival_ms  该帧在客户端 decode() 返回的时刻，相对采集起点 t0 的毫秒数
  pts_s       该帧的媒体时间戳（秒）
两者来源必须一致（同一台机器、同一个 perf_counter 基准），否则差值无意义。
"""

STALL_EPS_MS = 1.0  # 小于 1ms 的"缺水"属于抖动噪声，不计为一次卡顿


def _not_measured(reason: str, **extra) -> dict:
    out = {
        "measurement_status": "NOT_MEASURED",
        "model": "arrival-vs-playclock",
        "missing_reason": reason,
        "startup_delay_ms": None,
        "play_window_s": None,
        "stall_count": None,
        "stall_total_ms": None,
        "rebuffering_ratio": None,
        "buffer_min_ms": None,
        "buffer_mean_ms": None,
        "frames_rendered": None,
    }
    out.update(extra)
    return out


def simulate_playback(events, startup_buffer_ms: float = 1000.0,
                      play_rate: float = 1.0, frame_interval_ms: float | None = None,
                      window_ms: float | None = None) -> dict:
    """按恒定播放速率模拟播放，返回起播延迟与卡顿统计。

    startup_buffer_ms  起播前需要积攒的媒体时长（缓冲水位达到该值才开始播）
    play_rate          播放速率，1.0 为实时；小于 1 相当于慢放（缓冲更充裕）
    frame_interval_ms  单帧应占的媒体时长；None 时由相邻 PTS 差的中位数推定
    window_ms          采集窗口的墙钟结束时刻（相对 t0，毫秒）。给了它，就把
                       「窗口结束了、这些媒体时间还没到」也算成缺水；不给则只算到
                       最后一帧到达为止，重度拥塞档位会因此显得比实际顺畅。

    `stall_total_ms` 只统计"起播之后"的缺水时间；起播前的等待记在 `startup_delay_ms`，
    两者不能相加后叫"卡顿"——起播慢和播放中卡顿是两种不同的体验问题。
    """
    ev = [(float(a), float(p)) for a, p in events if a is not None and p is not None]
    if len(ev) < 2:
        return _not_measured("有效帧少于 2 帧，无法构成播放序列")

    ev.sort(key=lambda x: x[0])
    if frame_interval_ms is None:
        gaps = sorted(b - a for (_, a), (_, b) in zip(ev, ev[1:]) if b > a)
        if not gaps:
            return _not_measured("PTS 单调性异常，无法推定帧间隔")
        frame_interval_ms = gaps[len(gaps) // 2]

    first_arrival, first_pts = ev[0]
    media_max = first_pts                    # 已到达的最大媒体时间
    play_pos = None                          # 播放位置（媒体时间）
    play_clock = None                        # 起播时刻（arrival 基准）
    startup_delay_ms = None
    stall_count = 0
    stall_total_ms = 0.0
    in_stall = False
    buffer_samples = []
    rendered = 0
    prev_arrival = first_arrival

    for arrival, pts in ev:
        dt_ms = max(0.0, arrival - prev_arrival) * play_rate
        prev_arrival = arrival
        media_max = max(media_max, pts)

        if play_pos is None:
            # 未起播：只在缓冲水位达到阈值时开播
            if (media_max - first_pts) * 1000.0 >= startup_buffer_ms:
                play_pos = first_pts
                play_clock = arrival
                startup_delay_ms = arrival - first_arrival
            continue

        # 已起播：播放时钟前进，但不得超过已到达的媒体数据
        wanted = play_pos + dt_ms / 1000.0
        if wanted > media_max:
            short_ms = (wanted - media_max) * 1000.0
            play_pos = media_max
            if short_ms > STALL_EPS_MS:
                stall_total_ms += short_ms
                if not in_stall:
                    stall_count += 1
                    in_stall = True
            # 缺水期间缓冲区恒为 0，不参与均值（否则均值被 0 拉低，掩盖真实水位）
            buffer_samples.append(0.0)
        else:
            play_pos = wanted
            in_stall = False
            buffer_samples.append((media_max - play_pos) * 1000.0)
        rendered += 1

    if play_pos is None:
        return _not_measured(
            f"起播缓冲阈值 {startup_buffer_ms}ms 在采集窗口内未被填满，未起播",
            startup_buffer_ms=startup_buffer_ms,
            play_rate=play_rate,
            observed_media_span_ms=round((media_max - first_pts) * 1000.0, 2),
            frames=len(ev),
        )

    play_window_s = (ev[-1][0] - play_clock) / 1000.0

    # 采集窗口结束后仍未到达的媒体时间：真实播放器在这里是黑屏/停住，
    # 不计入就等于给重度拥塞档位发一张"看起来不卡"的通行证。
    tail_stall_ms = 0.0
    if window_ms is not None and window_ms > ev[-1][0]:
        tail_ms = (window_ms - ev[-1][0]) * play_rate
        wanted = play_pos + tail_ms / 1000.0
        if wanted > media_max:
            tail_stall_ms = (wanted - media_max) * 1000.0
            if tail_stall_ms > STALL_EPS_MS:
                stall_total_ms += tail_stall_ms
                if not in_stall:
                    stall_count += 1
                buffer_samples.append(0.0)
        play_window_s = (window_ms - play_clock) / 1000.0

    # 重缓冲占比 = 缺水时长 / 起播后的播放时长；分母为 0 时无意义，直接给 None
    ratio = round(stall_total_ms / (play_window_s * 1000.0), 4) if play_window_s > 0 else None

    return {
        "measurement_status": "MODEL_ONLY",
        "model": "arrival-vs-playclock",
        "missing_reason": "恒定播放速率假设下的模拟值，非播放器实测；"
                          "未含解码前缓冲/渲染队列/vsync/A-V 同步，真实播放器只会更差",
        "startup_buffer_ms": startup_buffer_ms,
        "play_rate": play_rate,
        "frame_interval_ms": round(frame_interval_ms, 3),
        "startup_delay_ms": round(startup_delay_ms, 2),
        "play_window_s": round(play_window_s, 3),
        "stall_count": stall_count,
        "stall_total_ms": round(stall_total_ms, 2),
        "tail_stall_ms": round(tail_stall_ms, 2),
        "rebuffering_ratio": ratio,
        "buffer_min_ms": round(min(buffer_samples), 2) if buffer_samples else None,
        "buffer_mean_ms": round(sum(buffer_samples) / len(buffer_samples), 2) if buffer_samples else None,
        "frames_rendered": rendered,
        "frames_total": len(ev),
    }


def load_frame_trace(path) -> list[tuple[float, float]]:
    """读取 frames.csv（collector v0.4+ 生成），返回 [(arrival_ms, pts_s), ...]。

    文件不存在时返回空列表而不是抛异常：旧批次没有该文件是正常状态，
    调用方据此把指标标成 NOT_MEASURED，而不是让整批分析失败。
    """
    import csv
    from pathlib import Path

    p = Path(path)
    if not p.exists():
        return []
    out = []
    with open(p, "r", newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                out.append((float(row["arrival_ms"]), float(row["pts_s"])))
            except (KeyError, TypeError, ValueError):
                continue
    return out
