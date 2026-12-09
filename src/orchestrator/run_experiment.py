"""
Stream QoE Lab - 单次实验编排器 (v0.1)

设计依据（对外可辩护门槛）：
- 每次实验唯一 ID，配置/日志/指标可关联
- 客户端指标有明确起止事件，命名诚实（不把 decode first frame 说成 user visible first frame）
- 服务端/推流端/客户端三方日志全部归档，便于独立复核
- 失败实验不静默删除，status 字段显式记录

用法:
    python src/orchestrator/run_experiment.py --profile normal --repeats 1
"""

import argparse
import csv
import datetime as dt
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import av

BASE = Path(__file__).resolve().parents[2]
MTX_DIR = BASE / "tools" / "mediamtx"
MTX_EXE = MTX_DIR / "mediamtx.exe"
MTX_CFG = BASE / "config" / "mediamtx.yml"
FFMPEG = Path(r"D:\test\ffmpeg-2025-05-15-git-12b853530a-essentials_build\ffmpeg-2025-05-15-git-12b853530a-essentials_build\bin\ffmpeg.exe")
MEDIA_DIR = BASE / "media"
DEFAULT_SRC_NAME = "src_1080p30_10s.mp4"
# v0.5: 源码率不再是隐含常量。P1（MediaQualityLab）的码率阶梯要求「同一段内容、不同码率」，
# 因此档位可以自带 src 字段，未声明时回落到 DEFAULT_SRC_NAME，保证旧批次口径不变。
SRC_MEDIA = MEDIA_DIR / DEFAULT_SRC_NAME
EXP_ROOT = BASE / "experiments"
INDEX_CSV = EXP_ROOT / "index.csv"

RTSP_PORT = 8554          # MediaMTX 真实监听端口
PROXY_PORT = 8555         # 劣化代理监听端口（客户端连这里）
RTSP_PATH = "/live"

NETEM_PROXY = BASE / "src" / "control" / "netem_proxy.py"
# v0.6 (B5)：RTSP 应用层代理 + UDP 中继。TCP 代理无法真实丢包，丢包必须走 UDP 路径。
RTSP_RELAY = BASE / "src" / "control" / "rtsp_udp_relay.py"
RELAY_PORT = PROXY_PORT          # 对客户端而言只有一个「劣化入口」端口，语义不变
RELAY_SEED = 20261210            # 种子基值
# 每次重复用「基值 + 序号」派生独立种子：种子写进 config/metrics 仍可复现，
# 但 n 次重复是 n 个独立随机样本。早期三次重复共用同一个固定种子，
# 实际是同一套丢包位置跑三遍（方差恒为 0），不能当作稳定性证据。

# 网络条件档位：单变量原则，一次只改一个维度
PROFILES = {
    "normal":        {"delay_ms": 0,   "jitter_ms": 0,  "rate_kbps": 0,    "note": "直连，无人工劣化"},
    "delay_200":     {"delay_ms": 200, "jitter_ms": 0,  "rate_kbps": 0,    "note": "单向 200ms 固定延迟"},
    "jitter_100_50": {"delay_ms": 100, "jitter_ms": 50, "rate_kbps": 0,    "note": "100ms 延迟 ±50ms 抖动"},
    "rate_2000":     {"delay_ms": 0,   "jitter_ms": 0,  "rate_kbps": 2000, "note": "2Mbps 吞吐上限，约为源码率 49%，重度拥塞"},
    "rate_3500":     {"delay_ms": 0,   "jitter_ms": 0,  "rate_kbps": 3500, "note": "3.5Mbps 吞吐上限，约为源码率 86%，轻度拥塞"},
    # v0.5 打通档：网络条件不变，只换源码率，用来回答「同一网络下换更低码率档是否真的救回来」。
    # src 为该档显式声明的媒体文件名，缺省档位一律回落到 src_1080p30_10s.mp4。
    "rate_2000_konvid1500": {
        "delay_ms": 0, "jitter_ms": 0, "rate_kbps": 2000,
        "src": "src_konvid_1080p30_1500k.mp4",
        "note": "2Mbps 上限 + 1500kbps 真实素材源（码率低于上限，对应 P1 阶梯 1500k 档）",
    },
    "rate_3500_konvid1500": {
        "delay_ms": 0, "jitter_ms": 0, "rate_kbps": 3500,
        "src": "src_konvid_1080p30_1500k.mp4",
        "note": "3.5Mbps 上限 + 1500kbps 真实素材源（网络充足对照）",
    },
    "rate_2000_konvid3000": {
        "delay_ms": 0, "jitter_ms": 0, "rate_kbps": 2000,
        "src": "src_konvid_1080p30_3000k.mp4",
        "note": "2Mbps 上限 + 3000kbps 真实素材源（码率高于上限，对应 P1 阶梯高码率档）",
    },
    "rate_3500_konvid3000": {
        "delay_ms": 0, "jitter_ms": 0, "rate_kbps": 3500,
        "src": "src_konvid_1080p30_3000k.mp4",
        "note": "3.5Mbps 上限 + 3000kbps 真实素材源（网络充足对照）",
    },
    # ---------------------------------------------------------------- v0.6 B5：真实丢包
    # 为什么单独一批：TCP 代理丢不了包，v0.5 之前所有「受限带宽」结论都是靠限速间接制造
    # 服务端丢帧（reader too slow），不是丢包。这一批第一次把「丢包」作为自变量的真实取值。
    #
    # 单变量设计：
    #   udp_loss0 → udp_loss1 → udp_loss3：只改丢包率，其余全同（含同一源、同一中继）；
    #   udp_loss3_konvid1500：只改源码率，用来回答「同样 3% 丢包下换低码率档是否真的更抗丢包」。
    #   udp_direct：不经中继的 UDP 直连，用来证明中继本身没有引入额外劣化（对照中继开销）。
    "udp_loss0_konvid3000": {
        "delay_ms": 0, "jitter_ms": 0, "rate_kbps": 0, "transport": "udp", "loss_pct": 0.0,
        "src": "src_konvid_1080p30_3000k.mp4",
        "note": "UDP 传输经中继但不丢包（loss 档的基线：中继开销与 UDP 传输的影响都在里面）",
    },
    "udp_loss1_konvid3000": {
        "delay_ms": 0, "jitter_ms": 0, "rate_kbps": 0, "transport": "udp", "loss_pct": 1.0,
        "src": "src_konvid_1080p30_3000k.mp4",
        "note": "UDP 传输 + RTP 1% 均匀独立丢包（3000kbps 源）",
    },
    "udp_loss3_konvid3000": {
        "delay_ms": 0, "jitter_ms": 0, "rate_kbps": 0, "transport": "udp", "loss_pct": 3.0,
        "src": "src_konvid_1080p30_3000k.mp4",
        "note": "UDP 传输 + RTP 3% 均匀独立丢包（3000kbps 源）",
    },
    "udp_loss3_konvid1500": {
        "delay_ms": 0, "jitter_ms": 0, "rate_kbps": 0, "transport": "udp", "loss_pct": 3.0,
        "src": "src_konvid_1080p30_1500k.mp4",
        "note": "UDP 传输 + RTP 3% 丢包，改换 1500kbps 源（P1 阶梯 1500k 档），验证低码率抗丢包",
    },
    "udp_direct_konvid3000": {
        "delay_ms": 0, "jitter_ms": 0, "rate_kbps": 0, "transport": "udp", "loss_pct": 0.0,
        "src": "src_konvid_1080p30_3000k.mp4", "no_relay": True,
        "note": "UDP 直连 MediaMTX（不经中继），用于核验中继自身开销，不与丢包档混算",
    },
}


def profile_transport(profile: str) -> str:
    """该档位的 RTSP 传输方式，缺省 tcp（保持 v0.1~v0.5 全部历史口径不变）。"""
    return PROFILES[profile].get("transport", "tcp")


def profile_loss_pct(profile: str) -> float:
    """该档位声明要施加的 RTP 丢包率（%）；tcp 档一律 0。"""
    return float(PROFILES[profile].get("loss_pct", 0.0))


def source_media(profile: str) -> Path:
    """该档位实际推流的媒体文件：档位未声明 src 时回落到默认合成源。"""
    name = PROFILES[profile].get("src") or DEFAULT_SRC_NAME
    return MEDIA_DIR / name


def profile_url(profile: str) -> str:
    """
    客户端拉流地址：normal 与 no_relay 档直连 MediaMTX(8554)，其余档连劣化组件入口(8555)。
    no_relay 必须直连——否则会连到没人监听的 8555，客户端立即退出，
    跑出来的「失败」全是自己配错了端口，不是网络行为。
    """
    cfg = PROFILES[profile]
    direct = profile == "normal" or cfg.get("no_relay", False)
    port = RTSP_PORT if direct else PROXY_PORT
    return f"rtsp://127.0.0.1:{port}{RTSP_PATH}"


# ---------------------------------------------------------------- 工具函数

def now_id() -> str:
    return dt.datetime.now().strftime("%Y%m%dT%H%M%S")


def wait_port(host: str, port: int, timeout_s: float = 15.0) -> float:
    """返回等待到端口可连接的耗时（毫秒），超时抛异常。"""
    t0 = time.perf_counter()
    deadline = t0 + timeout_s
    while time.perf_counter() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return (time.perf_counter() - t0) * 1000.0
        except OSError:
            time.sleep(0.05)
    raise TimeoutError(f"port {host}:{port} not ready in {timeout_s}s")


def ffmpeg_version() -> str:
    out = subprocess.run([str(FFMPEG), "-version"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return out.stdout.splitlines()[0] if out.stdout else "unknown"


def mediamtx_version() -> str:
    out = subprocess.run([str(MTX_EXE), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return (out.stdout or out.stderr).strip()


def env_fingerprint() -> dict:
    import platform
    return {
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "pyav": av.__version__,
        "ffmpeg": ffmpeg_version(),
        "mediamtx": mediamtx_version(),
        "cpu_count": os.cpu_count(),
    }


SERVER_READY_PATTERN = "stream is available and online"
DISCARD_PATTERN = re.compile(r"discarding (\d+) frames")


def wait_stream_ready(server_log: Path, timeout_s: float = 15.0) -> dict:
    """
    v0.3: 用服务端日志就绪事件代替固定 time.sleep(2.0)。
    v0.1/v0.2 固定等 2 s，服务端就绪更早时客户端白白延后启动（污染首帧绝对值），
    就绪更晚时实验直接失败且原因不明。改为轮询日志中的推流就绪事件，
    读取失败时回退到定时等待，保证不引入新的失败点。
    """
    t0 = time.perf_counter()
    deadline = t0 + timeout_s
    while time.perf_counter() < deadline:
        try:
            text = server_log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if SERVER_READY_PATTERN in text:
            return {"mode": "log_event", "ready_ms": round((time.perf_counter() - t0) * 1000, 2)}
        time.sleep(0.05)
    # 兜底：日志读不到或事件未出现，退回固定等待，并显式标记降级
    time.sleep(2.0)
    return {"mode": "fallback_sleep_2s", "ready_ms": None,
            "note": "未在日志中捕获推流就绪事件，已降级为固定等待，本次首帧绝对值可比性下降"}


def parse_server_log(server_log: Path) -> dict:
    """
    从 MediaMTX 服务端日志提取**独立于 PyAV 采集器**的观测事实。

    为什么重要：rate 档"帧率下降"到底是网络造成的，还是客户端解码瓶颈造成的，
    这是面试必被追问的一点。服务端的 `reader is too slow, discarding N frames`
    是第三方组件自己记录的丢帧事实，与客户端采集代码完全独立，
    可以直接作为归因证据链的一环（网络限速 → 服务端读端跟不上 → 服务端主动丢帧 → 客户端帧数下降）。
    """
    if not server_log.exists():
        return {"error": "server.log missing"}
    text = server_log.read_text(encoding="utf-8", errors="replace")
    discards = [int(m.group(1)) for m in DISCARD_PATTERN.finditer(text)]
    return {
        "stream_online": SERVER_READY_PATTERN in text,
        "rtp_remux_to_smaller_packets": "RTP packets are too big" in text,
        "reader_too_slow_events": len(discards),
        "reader_too_slow_frames_total": sum(discards),
        "reader_too_slow_frames_seq": discards,
        "log_lines": text.count("\n") + 1,
        "source": "MediaMTX v1.22.1 server log（独立于 PyAV 采集器的第三方观测）",
    }


def media_fingerprint(src: Path | None = None) -> dict:
    import hashlib
    src = src or SRC_MEDIA
    if not src.exists():
        return {"error": "source media missing", "path": str(src)}
    h = hashlib.sha256()
    with open(src, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return {
        "path": str(src),
        "filename": src.name,
        "size_bytes": src.stat().st_size,
        "sha256": h.hexdigest(),
    }


# ---------------------------------------------------------------- 采集

COLLECTOR_VERSION = "v0.4"


def write_frame_trace(path: Path, rows) -> None:
    """逐帧轨迹写盘：frame_index, arrival_ms, pts_s。

    轨迹与 metrics.json 分开存有两个理由：
      1) 20 s @30fps ≈ 600 行，塞进 metrics.json 会让「一次实验一个 JSON」变成几十 KB，
         批量读 25 个批次时脚本明显变慢；
      2) 轨迹是原始观测，指标是派生结论，两者混在一个文件里，改口径时容易顺手改数据。
    """
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["frame_index", "arrival_ms", "pts_s"])
        w.writerows(rows)


def collect_client(duration_s: float, log_path: Path, url: str,
                   trace_path: Path | None = None, transport: str = "tcp") -> dict:
    """
    客户端采集：只用 PyAV 显式区分四类时间点。
      t0  : 采集函数进入（客户端启动）
      t1  : 首个 AVPacket 到达（TTFB 近似，网络侧可用）
      t2  : 首个 decoded frame（客户端解码首帧，非用户可见首帧）
      t3  : 窗口内最后一帧 decoded frame 返回时间
    三层都记录，命名不做跨层替换。

    v0.3 修正（依据 docs/VERIFICATION_v0.3.md）：
      1) 窗口结束后显式 flush 解码器。v0.1/v0.2 用 `packet.size == 0 -> continue`
         跳过了 demux 的 EOF 包，带 B 帧的源（src_1080p10s.mp4 has_b_frames=2）
         末尾最多 2 帧永不返回，帧计数存在系统性低估。合成源实测：100 帧源只数到 98。
      2) 新增 t3 与窗口内实测帧率，把"稳态 fps"从"用总时长倒推"改为
         "用实际首末帧间隔计算"，避免把启动期和窗口边界误差混进稳态指标。
    """
    metrics = {
        "collector_version": COLLECTOR_VERSION,
        "event_definitions": {
            "t0_client_launch": "采集函数进入时间（perf_counter 基准）",
            "t1_first_packet": "首个 AVPacket 从容器 demux 出来的时间",
            "t2_first_decoded_frame": "首个 AVPacket decode() 返回帧的时间",
            "t3_last_decoded_frame": "窗口内最后一个 decode() 返回帧的时间",
            "window_fps": "frames_decoded / (t3 - t2)，客户端解码侧窗口内实测帧率",
            "note": "t2 是客户端解码首帧，不等于用户可见首帧；用户可见首帧需要显示侧证据，v0.3 仍未测量",
            "frame_trace": "v0.4 起 frames.csv 逐帧记录 (arrival_ms, pts_s)，供 player_model 推算缓冲/卡顿；无法反推显示侧首帧",
        },
        "connect_ok": False,
    }
    lines = []
    trace = []
    t0 = time.perf_counter()
    t1 = None
    t2 = None
    t3 = None
    frames = 0
    frames_flushed = 0
    packets = 0
    empty_packets = 0
    decode_errors = 0
    first_pts = None
    stop_at = t0 + duration_s
    container = None
    stream = None

    # 传输方式显式声明并写进 metrics：同一份报告里 tcp/udp 数据必须可区分，
    # 否则「丢包导致体验下降」的归因会被传输方式本身混淆。
    av_options = {"rtsp_transport": transport, "fflags": "nobuffer"}
    if transport == "tcp":
        av_options["stimeout"] = "20000000"     # 仅 TCP 有连接/读超时语义
    else:
        # UDP 无 stimeout；用 max_delay 作为 reorder/jitter 容忍窗口（ffmpeg 默认 0.5s，此处显式写明）
        av_options["max_delay"] = "500000"
    metrics["rtsp_transport"] = transport

    try:
        container = av.open(
            url,
            options=av_options,
            timeout=(20.0, 20.0),
        )
        metrics["connect_ok"] = True
        metrics["t0_to_connect_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        stream = container.streams.video[0]
        metrics["codec"] = stream.codec_context.name
        metrics["resolution"] = f"{stream.codec_context.width}x{stream.codec_context.height}"
        lines.append(f"stream: codec={metrics['codec']} {metrics['resolution']}")

        for packet in container.demux(stream):
            packets += 1
            if t1 is None:
                t1 = time.perf_counter()
            if packet.size == 0:
                # demux 结束标志包本身不带数据，交给循环后的显式 flush 处理
                empty_packets += 1
                continue
            try:
                for frame in packet.decode():
                    frames += 1
                    now = time.perf_counter()
                    pts_s = float(frame.pts * frame.time_base) if frame.pts is not None else None
                    if t2 is None:
                        t2 = now
                        first_pts = pts_s
                    t3 = now
                    if trace_path is not None and pts_s is not None:
                        trace.append((len(trace), round((now - t0) * 1000, 3), round(pts_s, 6)))
            except av.error.InvalidDataError as e:
                decode_errors += 1
                lines.append(f"decode_error: {e}")
            if time.perf_counter() >= stop_at:
                break

        # v0.3: 显式 flush，把解码器缓冲里已经到达但尚未输出的尾帧取出来
        # 时间窗口已到的情况，这些帧同样是窗口内到达的，必须计入，否则帧计数系统性偏低
        try:
            for frame in stream.codec_context.decode(None):
                frames_flushed += 1
                t3 = time.perf_counter()
                # flush 出来的帧在窗口内已到达，只是滞留在解码器里；其真实到达时刻早于
                # 此刻，这里只能记窗口结束时刻，属保守偏晚（影响 ≤ 缓冲深度，通常 1~2 帧）
                if trace_path is not None and frame.pts is not None:
                    trace.append((len(trace), round((t3 - t0) * 1000, 3),
                                  round(float(frame.pts * frame.time_base), 6)))
        except Exception as e:
            metrics["flush_error"] = f"{type(e).__name__}: {e}"
        lines.append(f"flush: frames_flushed={frames_flushed}")

    except Exception as e:  # 失败也要落盘，不静默删除
        metrics["error"] = f"{type(e).__name__}: {e}"
    finally:
        if container is not None:
            try:
                container.close()
            except Exception:
                pass
        log_path.write_text("\n".join(lines), encoding="utf-8")
        # v0.4: 逐帧轨迹落盘。metrics.json 只存摘要，避免单文件膨胀几十倍；
        # 轨迹缺失时显式标记，让下游把缓冲类指标标成 NOT_MEASURED 而不是猜。
        if trace_path is not None:
            try:
                write_frame_trace(trace_path, trace)
                metrics["frame_trace"] = {
                    "path": trace_path.name,
                    "rows": len(trace),
                    "collector_version": COLLECTOR_VERSION,
                    "columns": "frame_index,arrival_ms,pts_s",
                    "note": "arrival_ms 相对 t0；播放器缓冲/卡顿由 src/orchestrator/player_model.py 离线推算，属 MODEL_ONLY",
                }
            except OSError as e:
                metrics["frame_trace"] = {"path": None, "rows": 0,
                                          "error": f"{type(e).__name__}: {e}"}
        else:
            metrics["frame_trace"] = {"path": None, "rows": 0,
                                      "note": "本次采集未启用逐帧轨迹"}

    metrics["packets"] = packets
    metrics["empty_packets"] = empty_packets
    metrics["frames_decoded"] = frames
    metrics["frames_flushed"] = frames_flushed
    metrics["frames_total"] = frames + frames_flushed
    metrics["decode_errors"] = decode_errors
    metrics["first_frame_pts_s"] = first_pts
    metrics["t0_to_first_packet_ms"] = round((t1 - t0) * 1000, 2) if t1 else None
    metrics["t0_to_first_decoded_frame_ms"] = round((t2 - t0) * 1000, 2) if t2 else None
    metrics["t1_to_t2_ms"] = round((t2 - t1) * 1000, 2) if (t1 and t2) else None

    # 窗口内实测帧率：用首末帧的真实间隔，不用采集时长倒推
    total_frames = frames + frames_flushed
    if t2 is not None and t3 is not None and t3 > t2 and total_frames > 1:
        metrics["measurement_window_s"] = round(t3 - t2, 4)
        metrics["window_fps"] = round((total_frames - 1) / (t3 - t2), 3)
    else:
        metrics["measurement_window_s"] = None
        metrics["window_fps"] = None

    metrics["status"] = "ok" if (total_frames > 0 and "error" not in metrics) else "failed"
    return metrics


# ---------------------------------------------------------------- 单次实验

def run_once(profile: str, seq: int, client_duration_s: float, batch: str = "adhoc",
             warmup_s: float = 2.0) -> dict:
    exp_id = f"exp_{now_id()}_{profile}_{seq:02d}"
    batch_dir = EXP_ROOT / batch
    batch_dir.mkdir(parents=True, exist_ok=True)
    exp_dir = batch_dir / exp_id
    exp_dir.mkdir(parents=True, exist_ok=True)

    server_log = open(exp_dir / "server.log", "w", encoding="utf-8")
    publish_log = open(exp_dir / "publish.log", "w", encoding="utf-8")

    server = None
    publisher = None
    proxy = None
    prof = PROFILES[profile]
    src_file = source_media(profile)
    url = profile_url(profile)
    transport = profile_transport(profile)
    loss_pct = profile_loss_pct(profile)
    relay_seed = RELAY_SEED + (seq - 1)   # 每次重复独立丢包序列，避免假样本量
    result = {"exp_id": exp_id, "profile": profile, "seq": seq, "client_url": url}
    proxy_stats_file = exp_dir / "proxy_stats.json"

    try:
        # 1) 启动服务端
        server = subprocess.Popen(
            [str(MTX_EXE), str(MTX_CFG)],
            cwd=str(MTX_DIR), stdout=server_log, stderr=subprocess.STDOUT,
        )
        result["server_ready_ms"] = round(wait_port("127.0.0.1", RTSP_PORT), 2)

        # 2) 非同条件时启动劣化组件（客户端侧唯一变量）
        #    TCP 档 → netem_proxy（延迟/抖动/限速，无丢包能力）
        #    UDP 档 → rtsp_udp_relay（RTSP 应用层代理 + RTP 中继，可真实丢包）
        #    两者的 listen 端口相同，客户端 URL 不变，避免"换了端口"混进结论。
        if profile != "normal" and not prof.get("no_relay"):
            if transport == "udp":
                relay_cmd = [sys.executable, str(RTSP_RELAY),
                             "--listen", str(RELAY_PORT), "--upstream", str(RTSP_PORT),
                             "--loss-pct", str(loss_pct), "--seed", str(relay_seed),
                             "--stats-file", str(proxy_stats_file)]
                if prof["delay_ms"] or prof["jitter_ms"] or prof["rate_kbps"]:
                    # 预留：UDP 中继本身不实现延迟/限速，混用会被如实记录为未生效
                    result["relay_unsupported_params"] = {
                        "delay_ms": prof["delay_ms"], "jitter_ms": prof["jitter_ms"],
                        "rate_kbps": prof["rate_kbps"],
                    }
                proxy = subprocess.Popen(relay_cmd, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
            else:
                proxy = subprocess.Popen(
                    [sys.executable, str(NETEM_PROXY),
                     "--listen", str(PROXY_PORT), "--upstream", str(RTSP_PORT),
                     "--delay-ms", str(prof["delay_ms"]),
                     "--jitter-ms", str(prof["jitter_ms"]),
                     "--rate-kbps", str(prof["rate_kbps"]),
                     "--stats-file", str(proxy_stats_file)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            result["proxy_ready_ms"] = round(wait_port("127.0.0.1", PROXY_PORT), 2)

        # 3) 推流（-re 实时、-stream_loop 保证客户端采集期间流不断；推流侧始终直连服务端）
        publisher = subprocess.Popen(
            [str(FFMPEG), "-hide_banner", "-loglevel", "info", "-re",
             "-stream_loop", "-1", "-i", str(src_file),
             "-c", "copy", "-f", "rtsp", "-rtsp_transport", "tcp",
             f"rtsp://127.0.0.1:{RTSP_PORT}{RTSP_PATH}"],
            stdout=publish_log, stderr=subprocess.STDOUT,
        )
        time.sleep(0.3)  # 给 MediaMTX 落盘首行日志
        # v0.3: 先用日志就绪事件确认推流已上线（替代盲等，避免服务端未就绪就开测），
        # 再叠加一个显式预热窗口。预热不是"等待就绪"，而是让客户端连接时服务端已有
        # 缓存的关键帧——v0.1/v0.2 用固定 sleep(2.0) 隐含了这个作用但从未记录，
        # 导致首帧绝对值里混入了一个不可见的实验条件。v0.3 把它变成显式参数并记录实际值。
        result["publisher_ready"] = wait_stream_ready(exp_dir / "server.log")
        t_ready = time.perf_counter()
        if warmup_s > 0:
            time.sleep(warmup_s)
        result["client_start_offset_ms"] = round((time.perf_counter() - t_ready) * 1000, 2)
        result["warmup_s"] = warmup_s

        # 4) 客户端采集（transport 由档位决定；udp 档才有丢包可谈）
        result["client"] = collect_client(client_duration_s, exp_dir / "client.log", url,
                                          trace_path=exp_dir / "frames.csv",
                                          transport=transport)

    finally:
        for proc in (proxy, publisher, server):
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        server_log.close()
        publish_log.close()

    # 代理自报的实测统计：用于核验「配置值」与「实际生效」是否一致
    observed = {}
    if proxy_stats_file.exists():
        try:
            observed = json.loads(proxy_stats_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            observed = {"error": "proxy_stats.json 解析失败"}

    result["env"] = env_fingerprint()
    result["media"] = media_fingerprint(src_file)
    result["config"] = {
        "protocol": "RTSP",
        "transport": transport,
        "transport_scope": "客户端拉流传输方式；推流侧始终 rtsp/tcp（推流侧不是被测对象）",
        "loss_pct_configured": loss_pct,
        "loss_supported": transport == "udp",
        "relay_seed": relay_seed if transport == "udp" and not prof.get("no_relay") else None,
        "client_url": url,
        "publish_url": f"rtsp://127.0.0.1:{RTSP_PORT}{RTSP_PATH}",
        "publish_mode": "ffmpeg -re -stream_loop -1 -c copy",
        "source_media": src_file.name,
        "client_duration_s": client_duration_s,
        "mediamtx_config": str(MTX_CFG),
        "network_profile": profile,
        "network_applied": {"delay_ms": prof["delay_ms"], "jitter_ms": prof["jitter_ms"],
                            "rate_kbps": prof["rate_kbps"], "loss_pct": loss_pct},
        "network_note": prof["note"],
        "network_observed": observed,
    }
    # v0.3: 服务端独立观测，用于"帧率下降归因"这类追问的证据链
    result["server_side"] = parse_server_log(exp_dir / "server.log")
    result["finished_at"] = dt.datetime.now().isoformat(timespec="seconds")

    (exp_dir / "metrics.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (exp_dir / "config.json").write_text(json.dumps(result["config"], ensure_ascii=False, indent=2), encoding="utf-8")
    append_index(result, exp_dir, batch_dir / "index.csv")
    return result


def append_index(result: dict, exp_dir: Path, index_csv: Path) -> None:
    fields = ["exp_id", "profile", "seq", "status", "server_ready_ms",
              "t0_to_first_packet_ms", "t0_to_first_decoded_frame_ms",
              "frames_decoded", "decode_errors", "finished_at", "dir",
              # v0.3 新增：口径版本、flush 后总帧数、窗口实测帧率、服务端独立观测
              "collector_version", "frames_flushed", "frames_total", "window_fps",
              "server_discard_frames", "server_rtp_remux", "publisher_ready_mode",
              # v0.4 新增：逐帧轨迹行数，0 表示该次实验没有轨迹（缓冲类指标不可推算）
              "frame_trace_rows",
              # v0.5 新增：本次实际推流的源文件，跨项目对照（P1 码率阶梯）时按它分组
              "source_media",
              # v0.6 新增：传输方式、配置丢包率、中继实测丢包（只有 udp 档有真实丢包）
              "transport", "loss_pct_configured", "relay_rtp_recv", "relay_rtp_dropped",
              "relay_effective_loss_pct"]
    client = result.get("client", {})
    server_side = result.get("server_side", {})
    config = result.get("config", {})
    relay_totals = (config.get("network_observed") or {}).get("totals") or {}
    row = {
        "exp_id": result["exp_id"],
        "profile": result["profile"],
        "seq": result["seq"],
        "status": client.get("status", "failed"),
        "server_ready_ms": result.get("server_ready_ms"),
        "t0_to_first_packet_ms": client.get("t0_to_first_packet_ms"),
        "t0_to_first_decoded_frame_ms": client.get("t0_to_first_decoded_frame_ms"),
        "frames_decoded": client.get("frames_decoded"),
        "decode_errors": client.get("decode_errors"),
        "finished_at": result.get("finished_at"),
        "dir": str(exp_dir),
        "collector_version": client.get("collector_version"),
        "frames_flushed": client.get("frames_flushed"),
        "frames_total": client.get("frames_total"),
        "window_fps": client.get("window_fps"),
        "server_discard_frames": server_side.get("reader_too_slow_frames_total"),
        "server_rtp_remux": server_side.get("rtp_remux_to_smaller_packets"),
        "publisher_ready_mode": (result.get("publisher_ready") or {}).get("mode"),
        "frame_trace_rows": (client.get("frame_trace") or {}).get("rows"),
        "source_media": (result.get("media") or {}).get("filename"),
        "transport": config.get("transport"),
        "loss_pct_configured": config.get("loss_pct_configured"),
        # 中继实测：配置值不等于生效值，报告里必须引用这一列而不是配置值
        "relay_rtp_recv": relay_totals.get("rtp_recv_packets"),
        "relay_rtp_dropped": relay_totals.get("rtp_dropped_packets"),
        "relay_effective_loss_pct": relay_totals.get("effective_loss_pct"),
    }
    new_file = not index_csv.exists()
    with open(index_csv, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new_file:
            w.writeheader()
        w.writerow(row)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="normal")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--batch", default="adhoc",
                    help="批次名，同一批数据落在 experiments/<batch>/ 下，避免不同口径的数据混在一起")
    ap.add_argument("--warmup", type=float, default=2.0,
                    help="服务端就绪后到客户端启动之间的显式预热时长（秒），v0.1/v0.2 隐含为 2.0 且未记录")
    args = ap.parse_args()

    if args.profile not in PROFILES:
        print(f"未知档位 {args.profile}；可选：{', '.join(PROFILES)}")
        return 2
    src = source_media(args.profile)
    if not src.exists():
        print(f"档位 {args.profile} 需要的源文件不存在：{src}")
        return 2

    EXP_ROOT.mkdir(parents=True, exist_ok=True)
    results = []
    for i in range(1, args.repeats + 1):
        r = run_once(args.profile, i, args.seconds, args.batch, warmup_s=args.warmup)
        c = r.get("client", {})
        s = r.get("server_side", {})
        print(f"[{r['exp_id']}] status={c.get('status')} "
              f"first_packet={c.get('t0_to_first_packet_ms')}ms "
              f"first_decode={c.get('t0_to_first_decoded_frame_ms')}ms "
              f"frames={c.get('frames_total')} (flushed={c.get('frames_flushed')}) "
              f"window_fps={c.get('window_fps')} "
              f"server_discard={s.get('reader_too_slow_frames_total')} "
              f"ready={((r.get('publisher_ready') or {}).get('mode'))}")
        results.append(r)

    ok = sum(1 for r in results if r.get("client", {}).get("status") == "ok")
    print(f"\n完成 {len(results)} 次，成功 {ok} 次，index: {EXP_ROOT / args.batch / 'index.csv'}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
