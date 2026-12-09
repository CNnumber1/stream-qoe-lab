"""
Stream QoE Lab - 批次分析 v0.1

输入：experiments/<batch>/ 下的各次 metrics.json
输出：
  1) experiments/<batch>/summary.csv      每档位的聚合统计
  2) experiments/<batch>/summary.md       Markdown 表（可直接贴进报告）
  3) experiments/<batch>/samples.csv      逐次明细，便于人工核对

口径说明（必须与 README 一致，否则指标会变成"看起来对"的数字）：
  first_packet_ms      客户端发起连接到收到第一个 AVPacket 的间隔（含 RTSP 握手 + 服务端等待首个关键帧）
  first_decode_ms      客户端发起连接到第一个解码帧返回的间隔
  frames_decoded       采集窗口内解出的帧数
  nominal_frames       采集窗口 × 源流帧率，代表"如果完全不丢"应到的帧数
  delivery_ratio       frames_decoded / nominal_frames，用来说明有多少帧没到客户端
  steady_fps           frames_decoded / (采样时长 - 首个解码帧延迟)，剔除启动期后的稳态到达帧率
                       —— 用它区分「启动慢」和「稳态丢帧」两种完全不同的体验问题

不做的事：不把上述任一项叫 MOS，不宣称代表用户主观感受。首帧指标只在客户端解码层测量，
用户可见首帧需要显示侧证据，本项目尚未采集。

v0.4 新增（播放器缓冲模型）：
  采集器 v0.4 起逐帧落盘 frames.csv（arrival_ms, pts_s）。本脚本用 player_model.py
  在"恒定播放速率"假设下推算起播延迟、卡顿次数与重缓冲占比，状态标为 MODEL_ONLY
  ——是模型值，不是播放器实测，禁止写成"实测卡顿"。
"""

import csv
import datetime as dt
import json
import statistics
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
EXP_ROOT = BASE / "experiments"
PROFILE_ORDER = ["normal", "delay_200", "jitter_100_50", "rate_3500", "rate_2000",
                 # v0.6 B5：UDP 丢包对照链（顺序即「从无劣化到有劣化」的阅读顺序）
                 "udp_direct_konvid3000", "udp_loss0_konvid3000", "udp_loss1_konvid3000",
                 "udp_loss3_konvid3000", "udp_loss3_konvid1500"]

# 起播缓冲阈值：模型假设值，不是任何真实播放器的实际配置。
# 取 1.0s 的理由：低于它会让"起播慢"看起来像"播放中卡顿"，掩盖两类不同问题；
# 高于它会吃掉缺测原因本身的可解释性。该值随结论一起写进报告，不允许事后偷改。
STARTUP_BUFFER_MS = 1000.0

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:  # 模型文件缺失时不能让整批分析失败，只是缓冲类指标退化为 NOT_MEASURED
    import player_model as pm
except ImportError:  # pragma: no cover
    pm = None

# ---------------------------------------------------------------- 标准指标覆盖矩阵
#
# 为什么需要这张表：JD 和评审用的词（TTFF / rebuffering_ratio / packet loss / 实际码率）
# 与本仓库实际测到的东西并不是一一对应。最危险的一个是 TTFF——
# 本仓库的 first_decode_ms 只到"解码器吐出一帧"，不是"显示侧真的呈现出第一帧"。
# 一旦把它写成 TTFF，报告就从"边界清楚"滑向"看起来完整"，这是不能接受的。
#
# 所以这里显式记录：哪些指标真的测了、哪些没测、没测的原因是什么、
# 哪个本地字段可以当近似、以及这个近似为什么**不等同**。
# 本表只描述能力，不产生任何数值；数值仍在 summary.csv / metrics.json 里。

STANDARD_METRICS = [
    {
        "standard": "TTFF（首帧显示）",
        "unit": "ms",
        "status": "NOT_MEASURED",
        "proxy_field": "first_decode_ms",
        "proxy_equivalent": False,
        "missing_reason": "first_decode_ms 的终点是 decode() 返回帧，早于播放器渲染/合成器提交；"
                          "缺少显示侧证据（PTS 上屏、vsync 提交、合成器帧计数）",
        "planned": "v0.4 起 player_model 给出 startup_delay_ms（起播延迟模型值），可作为 TTFF 上界的"
                   "模型估计；但要称 TTFF 仍需显示侧证据（合成器/vsync），故本行维持未测",
    },
    {
        "standard": "首帧解码延迟",
        "unit": "ms",
        "status": "MEASURED",
        "proxy_field": "first_decode_ms",
        "proxy_equivalent": True,
        "missing_reason": "",
        "planned": "",
    },
    {
        "standard": "会话建立时延（RTSP 握手）",
        "unit": "ms",
        "status": "MEASURED",
        "proxy_field": "seg_session_setup_ms",
        "proxy_equivalent": True,
        "missing_reason": "",
        "planned": "",
    },
    {
        "standard": "首包时延",
        "unit": "ms",
        "status": "MEASURED",
        "proxy_field": "first_packet_ms",
        "proxy_equivalent": True,
        "missing_reason": "",
        "planned": "含等待下一个 IDR，不是纯 RTT；拆解见 summary.md 三段表",
    },
    {
        "standard": "稳态帧率（窗口实测）",
        "unit": "fps",
        "status": "MEASURED",
        "proxy_field": "window_fps",
        "proxy_equivalent": True,
        "missing_reason": "",
        "planned": "",
    },
    {
        "standard": "交付率",
        "unit": "ratio",
        "status": "MEASURED",
        "proxy_field": "delivery_ratio",
        "proxy_equivalent": True,
        "missing_reason": "",
        "planned": "会被长首帧稀释，必须与 window_fps 一起读",
    },
    {
        "standard": "服务端丢帧数",
        "unit": "frames",
        "status": "MEASURED",
        "proxy_field": "server_discard_frames",
        "proxy_equivalent": True,
        "missing_reason": "",
        "planned": "第三方观测（MediaMTX server.log），只证明服务端丢了帧，不证明用户看到卡顿",
    },
    {
        "standard": "rebuffering_ratio（重缓冲时长占比）",
        "unit": "ratio",
        "status": "MODEL_ONLY",
        "proxy_field": "rebuffering_ratio",
        "proxy_equivalent": False,
        "missing_reason": "值为 player_model.py 在恒定播放速率假设下的模拟结果，不是播放器实测；"
                          "未包含解码前缓冲、渲染队列、vsync 提交、A/V 同步与自适应码率切换",
        "planned": "待独立播放器（mpv/GStreamer）实测交叉验证后转为 MEASURED",
    },
    {
        "standard": "stall_count（卡顿次数）",
        "unit": "次",
        "status": "MODEL_ONLY",
        "proxy_field": "stall_count",
        "proxy_equivalent": False,
        "missing_reason": "同 rebuffering_ratio：卡顿事件来自模型对缓冲水位触底次数的统计，非播放器实测",
        "planned": "同 rebuffering_ratio；另需真实播放器的 stall 事件日志作为对照",
    },
    {
        "standard": "avg_bitrate_kbps（客户端实际接收码率）",
        "unit": "kbps",
        "status": "NOT_MEASURED",
        "proxy_field": None,
        "proxy_equivalent": False,
        "missing_reason": "只有经过代理的档位有 bytes_s2c 计数，normal 档直连无字节统计；"
                          "且代理侧计数不等于客户端实际收到字节（受 TCP 重传/缓冲影响）",
        "planned": "在采集器侧统计 demux 出的 packet.size 累计，按窗口求平均",
    },
    {
        "standard": "packet_loss_pct（中继侧 RTP 丢包率）",
        "unit": "%",
        "status": "MEASURED",
        "proxy_field": "relay_effective_loss_pct",
        "proxy_equivalent": True,
        "missing_reason": "",
        "planned": "v0.6 B5 已做：RTSP over UDP + rtsp_udp_relay 在 RTP 路径按概率丢包，"
                   "0%/1%/3% 三档 + UDP 直连对照，实测值写入 proxy_stats.json。"
                   "边界：只丢 RTP（RTCP 无条件转发）、均匀独立丢包（无 burst/reorder）、"
                   "注入点在中继而非网卡。此值等于中继侧实际丢包率，"
                   "不等于客户端端到端丢包率（见下一条 e2e_packet_loss_pct）。",
    },
    {
        "standard": "e2e_packet_loss_pct（客户端端到端丢包率）",
        "unit": "%",
        "status": "NOT_MEASURED",
        "proxy_field": None,
        "proxy_equivalent": False,
        "missing_reason": "客户端侧只记录解码帧与 PTS，未统计收到的 RTP 序号，"
                          "因此回环内核缓冲溢出、UDP 校验失败等链路尾部丢包未被单独计数；"
                          "现有 relay_effective_loss_pct 是注入点丢包率，不能顶替端到端丢包率。",
        "planned": "可选：在采集器侧解析 RTP 序号做收包缺口统计（需改 PyAV 自定义 IO），"
                   "或在两端同时抓包比对；当前不作为必修项。",
    },
    {
        "standard": "jitter_actual_ms（到达间隔抖动）",
        "unit": "ms",
        "status": "NOT_MEASURED",
        "proxy_field": None,
        "proxy_equivalent": False,
        "missing_reason": "只记录了施加的抖动配置值，未统计包到达间隔分布（需要 per-packet 时间戳序列）",
        "planned": "采集器增加 packet 到达时间序列后统计 P95-P50 / 标准差",
    },
]


def metric_coverage(rows: list[dict] | None = None) -> list[dict]:
    """返回标准指标覆盖矩阵，并（可选）对给定批次统计该字段实际有多少非空值。

    统计非空值的目的：文档写了"已测"不等于这批数据里真有值。
    两者不一致时，应当以数据为准回头修代码，而不是相信文档。
    """
    out = []
    for item in STANDARD_METRICS:
        rec = dict(item)
        field = item.get("proxy_field")
        if rows and field:
            vals = [r.get(field) for r in rows]
            rec["non_null"] = sum(1 for v in vals if v is not None)
            rec["total"] = len(vals)
            rec["observed_in_batch"] = rec["non_null"] > 0
        else:
            rec["non_null"] = None
            rec["total"] = len(rows) if rows else None
            rec["observed_in_batch"] = None
        out.append(rec)
    return out


def to_coverage_markdown(rows: list[dict] | None = None) -> str:
    cov = metric_coverage(rows)
    measured = [c for c in cov if c["status"] == "MEASURED"]
    modeled = [c for c in cov if c["status"] == "MODEL_ONLY"]
    missing = [c for c in cov if c["status"] == "NOT_MEASURED"]

    def _nn(c: dict) -> str:
        return "—" if c["non_null"] is None else f"{c['non_null']}/{c['total']}"

    lines = ["# 标准指标覆盖矩阵", ""]
    lines.append(f"已实测 **{len(measured)}** 项，仅模型推算 **{len(modeled)}** 项，"
                 f"未测 **{len(missing)}** 项（共 {len(cov)} 项）。"
                 f"本表由 `src/orchestrator/analyze.py` 生成，"
                 f"通过 `python src/orchestrator/analyze.py --coverage [--batch <批次>]` 刷新。")
    lines += ["", "> 空白处不填 0，也不填估算值。未测就是未测，原因写在表里——"
                  "把缺测指标估一个数填上去，比缺测本身危害更大。",
              ">",
              "> 三档状态：**MEASURED** = 采集器直接测得；**MODEL_ONLY** = 由模型在明确假设下推算，"
              "写进报告必须带「模型」二字；**NOT_MEASURED** = 既无数据、也无可靠模型。", ""]


    lines += ["## 已测量（有本仓库字段直接支撑）", "",
              "| 标准指标 | 单位 | 本仓库字段 | 批次内非空 | 口径限制 |",
              "|---|---|---|---|---|"]
    for c in measured:
        non_null = "—" if c["non_null"] is None else f"{c['non_null']}/{c['total']}"
        lines.append(f"| {c['standard']} | {c['unit']} | `{c['proxy_field']}` | {non_null} | "
                     f"{c['planned'] or '—'} |")

    lines += ["", "## 仅模型推算（MODEL_ONLY，禁止写成实测）", "",
              "| 标准指标 | 单位 | 模型字段 | 批次内非空 | 模型假设与不可宣称的边界 |",
              "|---|---|---|---|---|"]
    for c in modeled:
        lines.append(f"| {c['standard']} | {c['unit']} | `{c['proxy_field']}` | {_nn(c)} | "
                     f"{c['missing_reason']} |")

    lines += ["", "## 未测量（无字段、或仅有不等同的近似）", "",
              "| 标准指标 | 近似字段 | 近似是否等同 | 缺测原因 | 计划 |",
              "|---|---|---|---|---|"]
    for c in missing:
        proxy = f"`{c['proxy_field']}`" if c["proxy_field"] else "无"
        equiv = "等同" if c["proxy_equivalent"] else "**不等同**"
        lines.append(f"| {c['standard']} | {proxy} | {equiv} | {c['missing_reason']} | {c['planned']} |")

    if rows:
        gaps = [c for c in cov if c["status"] == "MEASURED" and c["observed_in_batch"] is False]
        lines += ["", "## 本批次的数据缺口", ""]
        if gaps:
            for c in gaps:
                lines.append(f"- `{c['proxy_field']}`：文档标记已测，但本批次全部为空——"
                             f"需要先确认是采集器没写这个字段，还是这批数据跑的是旧口径。")
        else:
            lines.append("- 无：所有标记为已测的字段在本批次中都有非空值。")

    lines += ["", "## 与其他文档的关系", "",
              "- 可信度分级（哪一级证据能支撑什么结论）：`docs/MEASUREMENT_TRUST_MATRIX.md`",
              "- 帧计数可信度：`reports/decoder_verification.md`",
              "- 首帧口径与不可比边界：`docs/VERIFICATION_v0.3.md`"]
    return "\n".join(lines)



def load_batch(batch: str) -> list[dict]:
    batch_dir = EXP_ROOT / batch
    rows = []
    for mf in sorted(batch_dir.glob("exp_*/metrics.json")):
        m = json.loads(mf.read_text(encoding="utf-8"))
        c = m.get("client", {})
        cfg = m.get("config", {})
        if c.get("status") != "ok":
            continue
        duration = cfg.get("client_duration_s") or 0
        fps = (m.get("media") or {}).get("fps") or 30
        # v0.3: 优先用 flush 后的总帧数；旧批次没有该字段，回退到 frames_decoded 并打标识
        frames = c.get("frames_total") if c.get("frames_total") is not None else (c.get("frames_decoded") or 0)
        first_dec = c.get("t0_to_first_decoded_frame_ms")
        nominal = duration * fps
        steady_window = duration - (first_dec or 0) / 1000.0
        server_side = m.get("server_side") or {}
        # v0.4: 有逐帧轨迹的批次才推算播放器缓冲/卡顿；旧批次没有轨迹，
        # 一律标 NOT_MEASURED，绝不拿帧数差反推一个"看起来像卡顿"的数字。
        # 传入采集窗口结束时刻，使"窗口结束仍未到达的媒体时间"也算缺水，
        # 否则重度拥塞档（帧数远低于墙钟）会被模型算成"比轻度拥塞还顺"。
        playback = _playback_from_trace(mf.parent, window_ms=(duration * 1000.0) if duration else None)
        # v0.6 B5：帧级断裂证据。丢包后 PTS 会出现 >1.6 倍帧间隔的跳变，
        # 这是「客户端真的少了帧」的直接证据，比 delivery_ratio 更能定位问题；
        # 缺轨迹时一律 None（未测），不填 0。
        gap = _frame_gaps_from_trace(mf.parent)
        # 三段拆解：把首帧延迟这个黑盒拆成「会话建立 / 等待首包 / 首包到可解码」，
        # 用于回答「施加了 X ms 单向延迟，为什么首帧慢了 N 倍」这类追问。
        t_conn = c.get("t0_to_connect_ms")
        t_pkt = c.get("t0_to_first_packet_ms")
        rows.append({
            "exp_id": m["exp_id"],
            "profile": m["profile"],
            "seq": m["seq"],
            "first_packet_ms": t_pkt,
            "first_decode_ms": first_dec,
            "seg_session_setup_ms": t_conn,
            "seg_connect_to_packet_ms": round(t_pkt - t_conn, 2) if (t_pkt is not None and t_conn is not None) else None,
            "seg_packet_to_frame_ms": round(first_dec - t_pkt, 2) if (first_dec is not None and t_pkt is not None) else None,
            "frames_decoded": frames,
            "nominal_frames": round(nominal, 1),
            "delivery_ratio": round(frames / nominal, 4) if nominal else None,
            "steady_fps": round(frames / steady_window, 2) if steady_window and steady_window > 0 else None,
            "source_bytes": (cfg.get("network_observed") or {}).get("bytes_s2c"),
            "duration_s": duration,
            # v0.3 新增：口径版本、flush 帧数、窗口内实测帧率、服务端独立丢帧观测
            "collector_version": c.get("collector_version") or "v0.2(legacy)",
            "frames_flushed": c.get("frames_flushed"),
            "window_fps": c.get("window_fps"),
            "server_discard_frames": server_side.get("reader_too_slow_frames_total"),
            "client_start_offset_ms": m.get("client_start_offset_ms"),
            # v0.4 新增：播放器缓冲模型输出，全部为 MODEL_ONLY，不能当实测卡顿用
            "playback_status": playback.get("measurement_status"),
            "startup_delay_ms": playback.get("startup_delay_ms"),
            "stall_count": playback.get("stall_count"),
            "stall_total_ms": playback.get("stall_total_ms"),
            "rebuffering_ratio": playback.get("rebuffering_ratio"),
            "buffer_min_ms": playback.get("buffer_min_ms"),
            "frame_trace_rows": (c.get("frame_trace") or {}).get("rows"),
            # v0.6 B5 新增：丢包链路证据。relay_* 来自中继侧 proxy_stats.json，
            # 是「实际丢了多少个 RTP 包」的计数，不是配置文件里的期望值——
            # 报告只能引用 *_effective_loss_pct，禁止用 loss_pct_configured 当实测。
            "transport": cfg.get("transport"),
            "decode_errors": c.get("decode_errors"),
            "loss_pct_configured": cfg.get("loss_pct_configured"),
            "relay_rtp_recv": (cfg.get("network_observed") or {}).get("totals", {}).get("rtp_recv_packets"),
            "relay_rtp_dropped": (cfg.get("network_observed") or {}).get("totals", {}).get("rtp_dropped_packets"),
            "relay_effective_loss_pct": (cfg.get("network_observed") or {}).get("totals", {}).get("effective_loss_pct"),
            "frame_gaps": gap.get("frame_gap_count"),
            "frame_gap_media_ms": gap.get("frame_gap_media_ms"),
        })
    return rows


GAP_RATIO_THRESHOLD = 1.6  # >1.6 倍帧间隔才算断裂；抖动/可变帧率会导致轻微不齐，避免误报


def _frame_gaps_from_trace(exp_dir: Path) -> dict:
    """统计 PTS 断裂：相邻解码帧 PTS 差超过 1.6 倍中位帧间隔即算一次断裂。

    这条指标回答的是「丢包之后客户端到底少了多少媒体时间」，用 PTS 而非墙钟，
    因此不受网络到达抖动影响。缺轨迹或帧数过少时返回空 dict（视为未测）。
    """
    path = exp_dir / "frames.csv"
    if not path.exists():
        return {}
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            pts = [float(r["pts_s"]) for r in csv.DictReader(f) if r.get("pts_s")]
    except Exception:
        return {}
    if len(pts) < 50:
        return {}
    diffs = [b - a for a, b in zip(pts, pts[1:])]
    step = statistics.median(diffs)
    if step <= 0:
        return {}
    gaps = [d for d in diffs if d > step * GAP_RATIO_THRESHOLD]
    return {"frame_gap_count": len(gaps),
            "frame_gap_media_ms": round(sum(gaps) * 1000.0, 1),
            "frame_gap_max_ms": round(max(gaps) * 1000.0, 1) if gaps else 0.0}


def _playback_from_trace(exp_dir: Path, window_ms: float | None = None) -> dict:
    """读 frames.csv 并跑播放器模型；任何一环缺失都返回 NOT_MEASURED 而不是 0。

    window_ms 传采集窗口的墙钟结束时刻（相对 t0），让"窗口结束仍未到达的媒体时间"
    也计入缺水；为 None 时模型只算到最后一帧到达为止，对重度拥塞档位会偏乐观。
    """
    if pm is None:
        return {"measurement_status": "NOT_MEASURED",
                "missing_reason": "player_model.py 未加载"}
    trace_path = exp_dir / "frames.csv"
    try:
        trace = pm.load_frame_trace(trace_path)
    except Exception as e:  # 单次实验的坏轨迹不应该让整批分析中断
        return {"measurement_status": "NOT_MEASURED",
                "missing_reason": f"轨迹读取失败 {type(e).__name__}: {e}"}
    if not trace:
        return {"measurement_status": "NOT_MEASURED",
                "missing_reason": "无 frames.csv（采集器 v0.3 及更早批次）"}
    try:
        return pm.simulate_playback(trace, startup_buffer_ms=STARTUP_BUFFER_MS, window_ms=window_ms)
    except Exception as e:
        return {"measurement_status": "NOT_MEASURED",
                "missing_reason": f"模型计算失败 {type(e).__name__}: {e}"}


def aggregate(rows: list[dict]) -> list[dict]:
    out = []
    by_profile: dict[str, list[dict]] = {}
    for r in rows:
        by_profile.setdefault(r["profile"], []).append(r)

    order = [p for p in PROFILE_ORDER if p in by_profile] + \
            [p for p in by_profile if p not in PROFILE_ORDER]

    for prof in order:
        items = by_profile[prof]
        rec = {"profile": prof, "n": len(items)}
        for key in ("first_packet_ms", "first_decode_ms", "frames_decoded",
                    "delivery_ratio", "steady_fps",
                    "seg_session_setup_ms", "seg_connect_to_packet_ms", "seg_packet_to_frame_ms",
                    "window_fps", "server_discard_frames", "frames_flushed",
                    "startup_delay_ms", "stall_count", "stall_total_ms",
                    "rebuffering_ratio", "buffer_min_ms",
                    "decode_errors", "loss_pct_configured",
                    "relay_rtp_recv", "relay_rtp_dropped", "relay_effective_loss_pct",
                    "frame_gaps", "frame_gap_media_ms"):
            vals = [i[key] for i in items if i[key] is not None]
            if not vals:
                rec[key + "_mean"] = None
                rec[key + "_min"] = None
                rec[key + "_max"] = None
                rec[key + "_range"] = None
                rec[key + "_sd"] = None
                continue
            rec[key + "_mean"] = round(statistics.fmean(vals), 3)
            rec[key + "_min"] = round(min(vals), 3)
            rec[key + "_max"] = round(max(vals), 3)
            # 极差用于回答「这次结果是不是偶然」：同一档位极差过大说明环境不可控
            rec[key + "_range"] = round(max(vals) - min(vals), 3)
            rec[key + "_sd"] = round(statistics.stdev(vals), 3) if len(vals) > 1 else 0.0
        out.append(rec)
    return out


def to_markdown(summary: list[dict]) -> str:
    lines = [
        "| 档位 | n | 首包 ms（均值/min~max） | 首帧解码 ms（均值/min~max） | 帧数（均值） | 交付率 | 稳态 fps | 窗口实测 fps | 服务端丢帧 | flush 帧数 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in summary:
        lines.append(
            f"| {s['profile']} | {s['n']} | "
            f"{s['first_packet_ms_mean']}（{s['first_packet_ms_min']}~{s['first_packet_ms_max']}） | "
            f"{s['first_decode_ms_mean']}（{s['first_decode_ms_min']}~{s['first_decode_ms_max']}） | "
            f"{s['frames_decoded_mean']} | {s['delivery_ratio_mean']} | {s['steady_fps_mean']} | "
            f"{s['window_fps_mean']} | {s['server_discard_frames_mean']} | {s['frames_flushed_mean']} |"
        )

    loss_rows = [s for s in summary if s.get("relay_rtp_recv_mean") is not None]
    if loss_rows:
        lines += ["", "## 丢包链路证据（中继侧实测，非配置值）", "",
                  "| 档位 | n | RTP 到达包 | RTP 丢弃包 | 实测丢包率 % | 配置丢包率 % | 客户端解码错误 |",
                  "|---|---|---|---|---|---|---|"]
        for s in summary:
            if s.get("relay_rtp_recv_mean") is None:
                lines.append(f"| {s['profile']} | {s['n']} | —（无中继） | — | — | "
                             f"{s['loss_pct_configured_mean']} | {s['decode_errors_mean']} |")
                continue
            lines.append(
                f"| {s['profile']} | {s['n']} | {s['relay_rtp_recv_mean']:.0f} | "
                f"{s['relay_rtp_dropped_mean']:.0f} | {s['relay_effective_loss_pct_mean']} | "
                f"{s['loss_pct_configured_mean']} | {s['decode_errors_mean']} |"
            )
        lines += ["",
                  "「实测丢包率」= 中继实际丢弃的 RTP 包 / 中继实际收到的 RTP 包，逐次写入 `proxy_stats.json`。",
                  "「配置丢包率」只是命令行参数，**不能**作为丢包已生效的证据；两者接近才说明注入真的发生了。",
                  "「—（无中继）」表示该档位直连 MediaMTX，没有中继侧计数，不代表丢包为 0。"]

        lines += ["", "## 帧级断裂（客户端解码轨迹实测，PTS 口径）", "",
                  "| 档位 | n | 断裂次数 | 缺失媒体时长 ms | 折合媒体时间占比 |",
                  "|---|---|---|---|---|"]
        for s in summary:
            if s.get("frame_gaps_mean") is None:
                lines.append(f"| {s['profile']} | {s['n']} | 未测（无轨迹） | 未测 | 未测 |")
                continue
            dur_ms = (s.get("duration_s_mean") or 20.0) * 1000.0
            share = ""
            if s.get("frame_gap_media_ms_mean") is not None:
                share = f"{s['frame_gap_media_ms_mean'] / dur_ms * 100:.2f}%"
            lines.append(
                f"| {s['profile']} | {s['n']} | {s['frame_gaps_mean']:.1f} | "
                f"{s['frame_gap_media_ms_mean']} | {share} |"
            )
        lines += ["",
                  "断裂判定：相邻解码帧 PTS 差 > 1.6 × 中位帧间隔。它证明「客户端确实少了这段媒体时间」，",
                  "与链路丢包率不是 1:1——丢一个参考帧会让其后若干帧一起解不出来，故放大倍数可 >1。",
                  "该指标只反映解码层缺帧，不量化画质损伤（花屏/块效应需逐帧比对），不要当成画质结论。"]

    lines += ["", "## 首帧延迟三段拆解（ms）", "",
              "| 档位 | 会话建立 | 连接→首包 | 首包→可解码首帧 | 合计 |",
              "|---|---|---|---|---|"]
    for s in summary:
        lines.append(
            f"| {s['profile']} | {s['seg_session_setup_ms_mean']} | "
            f"{s['seg_connect_to_packet_ms_mean']} | {s['seg_packet_to_frame_ms_mean']} | "
            f"{s['first_decode_ms_mean']} |"
        )
    lines += ["", "## 播放器缓冲模型（MODEL_ONLY，非实测）", "",
              f"起播缓冲阈值假设 {STARTUP_BUFFER_MS:.0f} ms、恒定 1x 播放速率；"
              "输入为采集器逐帧轨迹，输出为模型推算值。",
              "",
              "| 档位 | n | 起播延迟 ms（模型） | 卡顿次数（模型） | 重缓冲时长 ms（模型） | 重缓冲占比（模型） | 缓冲最低水位 ms |",
              "|---|---|---|---|---|---|---|"]
    for s in summary:
        lines.append(
            f"| {s['profile']} | {s['n']} | {s['startup_delay_ms_mean']} | "
            f"{s['stall_count_mean']} | {s['stall_total_ms_mean']} | "
            f"{s['rebuffering_ratio_mean']} | {s['buffer_min_ms_mean']} |"
        )

    lines += ["", "## 口径与边界", "",
              "- 帧数取采集器 flush 后的总帧数（v0.3 起），旧批次（无该字段）回退到 frames_decoded，",
              "  其值系统性偏小（见 reports/decoder_verification.md）。",
              "- 「服务端丢帧」来自 MediaMTX server.log 的 `reader is too slow, discarding N frames`，",
              "  是独立于自研 PyAV 采集器的第三方观测，用于区分「网络/服务端处理瓶颈」与「客户端解码瓶颈」。",
              "- 首包时间包含「等下一个关键帧」的等待（源关键帧间隔 1.0s），不是纯网络 RTT；",
              "  各档位预热口径一致时档间可比，绝对值不可解释为网络时延。",
              "- 「首包→可解码首帧」的主要成分是『等到下一个 IDR』，长度 = (关键帧间隔 − 连接时刻相位)，",
              "  实测在 299~1638ms 之间随档位跳动；该段**不是网络性能指标**，禁止用来比较档位优劣。",
              "- 「连接→首包」实测各档位均仅 25~36ms，说明代理对数据面首包到达几乎没有可见影响；",
              "  延迟/抖动档位的首帧增量主要来自会话建立（RTSP 握手往返）阶段，不是媒体数据被拖慢。",
              "- 「播放器缓冲模型」一栏全部由 `src/orchestrator/player_model.py` 在恒定播放速率假设下推算，",
              "  状态为 MODEL_ONLY：它回答「这段帧到达序列放到理想播放器上会不会卡」，",
              "  不等于「用户实际卡了几下」——真实播放器还有解码前缓冲、渲染队列、vsync 与 A/V 同步。",
              "- 仅采集器 v0.4+ 的批次有 frames.csv；旧批次该列全为空，属未测，不是 0。",
              "- 以上任何一项都不是 MOS，也不代表用户主观感受；用户可见首帧尚未采集（需显示侧证据）。"]
    return "\n".join(lines)


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", help="要汇总的批次目录名，如 batch03_v03")
    ap.add_argument("--coverage", action="store_true",
                    help="只输出标准指标覆盖矩阵到 reports/metric_coverage.md，不改写批次汇总文件")
    args = ap.parse_args()

    if args.coverage:
        rows = load_batch(args.batch) if args.batch else None
        md = to_coverage_markdown(rows)
        out = BASE / "reports" / "metric_coverage.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md + "\n", encoding="utf-8")
        print(md)
        print(f"\n已写入 {out}")
        return 0

    if not args.batch:
        print("需要 --batch <批次名>，或用 --coverage 只刷新覆盖矩阵")
        return 2

    rows = load_batch(args.batch)

    if not rows:
        print(f"批次 {args.batch} 没有可用数据")
        return 1
    summary = aggregate(rows)
    batch_dir = EXP_ROOT / args.batch

    sample_fields = list(rows[0].keys())
    with open(batch_dir / "samples.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=sample_fields)
        w.writeheader()
        w.writerows(rows)

    sum_fields = list(summary[0].keys())
    with open(batch_dir / "summary.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=sum_fields)
        w.writeheader()
        w.writerows(summary)

    md = [f"# 批次 {args.batch} 对照结果", "",
          f"生成时间：{dt.datetime.now().isoformat(timespec='seconds')}",
          f"样本：{len(rows)} 次有效实验，{len(summary)} 个网络档位", "",
          to_markdown(summary), "",
          "口径见 src/orchestrator/analyze.py 文件头说明。交付率为 frames_decoded / (采样时长 × 30fps)，"
          "稳态 fps 已剔除首帧启动延迟，用于区分启动慢与稳态丢帧。"]
    (batch_dir / "summary.md").write_text("\n".join(md), encoding="utf-8")

    print("\n".join(md))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
