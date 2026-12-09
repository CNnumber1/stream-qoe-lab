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
"""

import csv
import datetime as dt
import json
import statistics
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
EXP_ROOT = BASE / "experiments"
PROFILE_ORDER = ["normal", "delay_200", "jitter_100_50", "rate_3500", "rate_2000"]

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
        "planned": "B4 播放器缓冲模型 + 独立播放器（mpv/GStreamer）交叉验证后才可称为 TTFF",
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
        "status": "NOT_MEASURED",
        "proxy_field": None,
        "proxy_equivalent": False,
        "missing_reason": "需要播放器侧缓冲水位/卡顿时长，当前采集的是解码器帧数，没有缓冲状态",
        "planned": "B4：player_model.py 记录缓冲水位与 stall 区间",
    },
    {
        "standard": "stall_count（卡顿次数）",
        "unit": "次",
        "status": "NOT_MEASURED",
        "proxy_field": None,
        "proxy_equivalent": False,
        "missing_reason": "同 rebuffering_ratio：无缓冲状态即无卡顿事件定义，不能事后由帧数反推",
        "planned": "B4",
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
        "standard": "packet_loss_pct（链路丢包率）",
        "unit": "%",
        "status": "NOT_MEASURED",
        "proxy_field": None,
        "proxy_equivalent": False,
        "missing_reason": "RTSP over TCP 下丢包被重传掩盖，代理也无法真实丢包（loss_supported=false）",
        "planned": "B5：RTSP over UDP + netem 等效丢包注入，1%/3% 两档 + normal 对照",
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
    missing = [c for c in cov if c["status"] != "MEASURED"]

    lines = ["# 标准指标覆盖矩阵", ""]
    lines.append(f"已测 **{len(measured)}** 项，未测 **{len(missing)}** 项"
                 f"（共 {len(cov)} 项）。本表由 `src/orchestrator/analyze.py` 生成，"
                 f"通过 `python src/orchestrator/analyze.py --coverage [--batch <批次>]` 刷新。")
    lines += ["", "> 空白处不填 0，也不填估算值。未测就是未测，原因写在表里——"
                  "把缺测指标估一个数填上去，比缺测本身危害更大。", ""]

    lines += ["## 已测量（有本仓库字段直接支撑）", "",
              "| 标准指标 | 单位 | 本仓库字段 | 批次内非空 | 口径限制 |",
              "|---|---|---|---|---|"]
    for c in measured:
        non_null = "—" if c["non_null"] is None else f"{c['non_null']}/{c['total']}"
        lines.append(f"| {c['standard']} | {c['unit']} | `{c['proxy_field']}` | {non_null} | "
                     f"{c['planned'] or '—'} |")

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
        })
    return rows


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
                    "window_fps", "server_discard_frames", "frames_flushed"):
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

    lines += ["", "## 首帧延迟三段拆解（ms）", "",
              "| 档位 | 会话建立 | 连接→首包 | 首包→可解码首帧 | 合计 |",
              "|---|---|---|---|---|"]
    for s in summary:
        lines.append(
            f"| {s['profile']} | {s['seg_session_setup_ms_mean']} | "
            f"{s['seg_connect_to_packet_ms_mean']} | {s['seg_packet_to_frame_ms_mean']} | "
            f"{s['first_decode_ms_mean']} |"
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
