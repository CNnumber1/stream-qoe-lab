# -*- coding: utf-8 -*-
"""ABR 沙盒指标计算（W4）——全批次的**唯一指标实现**。

为什么指标只在 Python 侧算：
页面（abr_player.html）只上报原始事件与采样序列。若页面里再算一遍派生指标，
就会出现两份定义，两边漂移后无法对账。这里每个函数都是纯函数，可被单测直接覆盖。

口径边界（写死在文档与报告里，禁止在对外表述中拔高）：

| 指标 | 是什么 | 不是什么 |
|---|---|---|
| `startup_render_ms` | 请求播放→首帧进入呈现管线（rVFC 回调） | 不是「用户可见首帧」，无显示器出光 |
| `stall_total_ms` | dash.js BUFFER_EMPTY→BUFFER_LOADED 配对的缓冲排空时长 | 是重缓冲事件**代理指标**，不是真实用户卡顿率 |
| `avg_bitrate_kbps` | 采样时间加权的**实际观看档位**码率 | 不是编码层面平均码率 |
| `download_kbps` | 服务端请求日志推算的链路实测吞吐 | 不是链路标称带宽 |

环境标记：`MEASURED_IN=container-headless-swiftshader`。
"""

import re

EVENT_EMPTY = "buffer_empty"
EVENT_LOADED = "buffer_loaded"


def pair_stalls(events, end_t_ms, min_gap_ms=0.0):
    """把 buffer_empty / buffer_loaded 事件配对成卡顿区间。

    返回 (stalls, orphan_loaded_count)：
    - stalls: [{"start_ms", "duration_ms", "censored"}]，censored=True 表示观测窗口
      在卡顿中结束，时长只能按下界计；
    - orphan_loaded: 没有起始 buffer_empty 的 buffer_loaded 事件数（事件乱序/重复），
      正常应为 0，非 0 说明该样本的事件流可疑。
    """
    evs = sorted([
        e for e in events if e.get("name") in (EVENT_EMPTY, EVENT_LOADED)
    ], key=lambda e: e.get("t") or 0.0)

    stalls = []
    open_start = None
    orphans = 0
    for e in evs:
        t = float(e.get("t") or 0.0)
        if e["name"] == EVENT_EMPTY:
            if open_start is None:
                open_start = t
            # 连续两次 buffer_empty：dash.js 在 seek/切换时可能重复派发，只认第一次
        else:  # buffer_loaded
            if open_start is None:
                orphans += 1
                continue
            dur = t - open_start
            if dur >= min_gap_ms:
                stalls.append({"start_ms": round(open_start, 2),
                               "duration_ms": round(dur, 2),
                               "censored": False})
            open_start = None
    if open_start is not None:
        dur = max(0.0, float(end_t_ms or open_start) - open_start)
        stalls.append({"start_ms": round(open_start, 2),
                       "duration_ms": round(dur, 2),
                       "censored": True})
    return stalls, orphans


def bitrate_weights(samples, ladder, t_begin_ms, t_end_ms, playing_only=False):
    """按采样序列做时间加权，得到各档位累计观看时长（秒）。

    采样点 i 的质量档代表 [t_i, t_{i+1}) 区间；窗口末尾用 t_end_ms 收口。
    只统计 [t_begin_ms, t_end_ms] 内的样本。

    playing_only=True 时只保留 buffer>0.05s 的采样——卡顿期间画面并未推进，
    但这些采样点的档位仍是「高档」，若一并加权，纯吞吐策略会因「选了高码率
    却一直在卡」而虚高平均码率。两个口径都输出，报告里必须写清用的哪个。
    """
    by_index = {}
    for rep in (ladder or []):
        idx = rep.get("index")
        if idx is None:
            idx = rep.get("qualityIndex")
        if idx is None:
            continue
        by_index[int(idx)] = rep

    pts = [s for s in samples if t_begin_ms <= float(s.get("t") or 0.0) <= t_end_ms]
    if playing_only:
        pts = [s for s in pts if float(s.get("buf") or 0.0) > 0.05]
    dwell = {}
    for i, s in enumerate(pts):
        t_i = float(s.get("t") or 0.0)
        t_next = float(pts[i + 1].get("t") or t_end_ms) if i + 1 < len(pts) else float(t_end_ms)
        dt = max(0.0, t_next - t_i) / 1000.0
        q = s.get("q")
        if q is None:
            continue
        dwell[int(q)] = dwell.get(int(q), 0.0) + dt
    return dwell, by_index


def avg_bitrate_kbps(samples, ladder, t_begin_ms, t_end_ms, playing_only=False):
    """观看码率：各档目标码率按停留时长加权平均。

    没有采样或全部采样缺档位时返回 None（不猜）。
    """
    dwell, by_index = bitrate_weights(samples, ladder, t_begin_ms, t_end_ms,
                                      playing_only=playing_only)
    total = sum(dwell.values())
    if total <= 0:
        return None
    acc = 0.0
    for q, sec in dwell.items():
        rep = by_index.get(int(q))
        if not rep:
            continue
        acc += float(rep.get("kbps") or 0.0) * sec
    return round(acc / total, 1)


def _rep_id(path):
    """从 init-streamN.m4s / chunk-streamN-00001.m4s 里取出 Representation id。"""
    m = re.search(r"stream(\d+)", path or "")
    return int(m.group(1)) if m else None


def download_stats(reqlog, video_ids=None):
    """从服务端请求日志统计视频/音频分片下载情况。

    reqlog 每条：{"path","bytes","t_start_ms","t_end_ms","status"}

    注意：ffmpeg 的 DASH muxer 把**每个 Representation** 编成一条 `streamN`，
    不是「stream0=视频 / stream1=音频」。本沙盒素材有 4 档视频时，
    stream0..stream3 全是视频；若哪天加入音轨，音频也会占用 streamN。
    因此不能按 stream0/stream1 硬编码区分，必须由调用方传入视频 Representation
    的 id 集合（runner 从 MPD 解析）。video_ids 为 None 时才退化为「全部算视频」。

    - init 段（init-streamN.m4s）单独计数，不计入吞吐；
    - 吞吐 = 分片字节数 ×8 / 覆盖的时间跨度（首片开始→末片结束）。
      注意并发预取会稀释单片下载时长，所以速率以服务端日志的字节/跨度为口径。
    """
    segs = [r for r in (reqlog or [])
            if re.search(r"chunk-stream\d+-\d+", r.get("path") or "") and r.get("bytes")]
    inits = [r for r in (reqlog or [])
             if re.search(r"init-stream\d+", r.get("path") or "")]

    if video_ids is None:
        video, audio = segs, []
    else:
        vids = set(int(v) for v in video_ids)
        video = [r for r in segs if _rep_id(r["path"]) in vids]
        audio = [r for r in segs if _rep_id(r["path"]) not in vids]

    def agg(rows):
        if not rows:
            return {"count": 0, "bytes": 0, "kbps": None, "mean_download_ms": None}
        bytes_total = sum(int(r["bytes"]) for r in rows)
        t0 = min(float(r["t_start_ms"]) for r in rows)
        t1 = max(float(r["t_end_ms"]) for r in rows)
        span_s = max(1e-3, (t1 - t0) / 1000.0)
        durs = [float(r["t_end_ms"]) - float(r["t_start_ms"]) for r in rows]
        return {
            "count": len(rows),
            "bytes": bytes_total,
            "kbps": round(bytes_total * 8 / span_s / 1000.0, 1),
            "mean_download_ms": round(sum(durs) / len(durs), 1),
        }

    out = agg(video)
    out["audio_count"] = len(audio)
    out["audio_bytes"] = sum(int(r["bytes"]) for r in audio)
    out["init_video_reqs"] = len([r for r in inits if video_ids is None
                                  or _rep_id(r["path"]) in set(int(v) for v in video_ids)])
    out["init_audio_reqs"] = len(inits) - out["init_video_reqs"] if video_ids is not None else 0
    return out


def summarize(report, reqlog, min_stall_ms=0.0, video_ids=None):
    """把一次样本的原始上报 + 服务端日志，折算成一行指标。

    report 缺关键字段时返回带 `error` 的行，不伪造 0 值。
    """
    if not isinstance(report, dict) or not report:
        return {"ok": False, "error": "no_report"}
    marks = report.get("marks") or {}
    events = report.get("events") or []
    samples = report.get("samples") or []
    ladder = report.get("ladder") or []
    end_t = report.get("end_t_ms")
    if end_t is None:
        end_t = max([float(s.get("t") or 0.0) for s in samples], default=0.0)

    first_frame = report.get("first_frame") or {}
    startup_render = first_frame.get("t")
    startup_playback = marks.get("playback_started")
    t_begin = startup_playback if startup_playback is not None else 0.0

    stalls, orphans = pair_stalls(events, end_t, min_gap_ms=min_stall_ms)
    stall_total = sum(s["duration_ms"] for s in stalls)
    measured = max(1e-3, float(end_t) - float(t_begin))

    q_changes = [e for e in events if e.get("name") == "quality_change"]
    frags = [e for e in events if e.get("name") == "fragment_loaded" and e.get("type") == "video"]

    dl = download_stats(reqlog, video_ids=video_ids)
    return {
        "ok": bool(report.get("ok")) and not report.get("error"),
        "error": report.get("error") or "",
        "label": report.get("label"),
        "strategy": report.get("strategy"),
        "dash_version": report.get("dash_version"),
        # 策略生效回读：与请求值不一致即为坏样本（说明 ABRStrategy 未切换）
        "abr_requested": report.get("abr_requested"),
        "abr_effective": report.get("abr_effective"),
        "end_reason": report.get("end_reason"),
        # 启动
        "startup_render_ms": startup_render,
        "startup_playback_ms": startup_playback,
        "startup_first_video_frag_ms": (frags[0]["t"] if frags else None),
        "startup_first_frag_bytes": (frags[0].get("bytes_hint") if frags else None),
        # 卡顿（代理指标）
        "stall_count": len(stalls),
        "stall_total_ms": round(stall_total, 1),
        "stall_max_ms": round(max([s["duration_ms"] for s in stalls], default=0.0), 1),
        "stall_censored": sum(1 for s in stalls if s["censored"]),
        "stall_orphan_loaded": orphans,
        "rebuffer_ratio": round(stall_total / measured, 4),
        "measured_ms": round(measured, 1),
        # 码率
        "avg_bitrate_kbps": avg_bitrate_kbps(samples, ladder, t_begin, end_t),
        # 仅「有画面在播」的时间段加权，卡顿期不计高档位，避免纯吞吐策略虚高
        "avg_bitrate_playing_kbps": avg_bitrate_kbps(samples, ladder, t_begin, end_t,
                                                     playing_only=True),
        "quality_changes": len(q_changes),
        "played_s": (report.get("final") or {}).get("currentTime"),
        # 下载侧
        "video_frags": dl["count"],
        "video_bytes": dl["bytes"],
        "download_kbps": dl["kbps"],
        "mean_frag_download_ms": dl["mean_download_ms"],
        "audio_frags": dl["audio_count"],
        "init_reqs": dl["init_video_reqs"] + dl["init_audio_reqs"],
        # 档位轨迹（便于人眼复核）
        "dwell_by_quality_s": {str(k): round(v, 2) for k, v in
                               bitrate_weights(samples, ladder, t_begin, end_t)[0].items()},
        "ladder_kbps": [rep.get("kbps") for rep in ladder],
    }


def aggregate(rows):
    """按 (link, strategy) 聚合：均值 / 中位 / 样本数与失败数。

    样本数 < 2 时中位数等于自身，不做任何显著性声称。
    """
    groups = {}
    for r in rows:
        groups.setdefault((r.get("link"), r.get("strategy")), []).append(r)
    out = []
    for (link, strat), rs in groups.items():
        ok_rows = [r for r in rs if r.get("ok")]
        rec = {"link": link, "strategy": strat,
               "n_total": len(rs), "n_ok": len(ok_rows),
               "errors": [r.get("error") for r in rs if not r.get("ok") and r.get("error")]}
        for key in ("startup_render_ms", "startup_playback_ms", "stall_count", "stall_total_ms",
                    "stall_max_ms", "rebuffer_ratio", "avg_bitrate_kbps",
                    "avg_bitrate_playing_kbps", "quality_changes",
                    "download_kbps", "mean_frag_download_ms", "video_frags"):
            vals = [float(r[key]) for r in ok_rows if r.get(key) is not None]
            if not vals:
                rec[key + "_mean"] = None
                rec[key + "_median"] = None
                continue
            vals_sorted = sorted(vals)
            n = len(vals_sorted)
            med = (vals_sorted[n // 2] if n % 2
                   else (vals_sorted[n // 2 - 1] + vals_sorted[n // 2]) / 2.0)
            rec[key + "_mean"] = round(sum(vals) / n, 2)
            rec[key + "_median"] = round(med, 2)
        out.append(rec)
    out.sort(key=lambda r: (str(r["link"]), str(r["strategy"])))
    return out
