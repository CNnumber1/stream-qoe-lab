# -*- coding: utf-8 -*-
"""阶跃链路下的策略响应归因（W4 v2）。

为什么单独写这个脚本而不是塞进 metrics.summarize：
metrics 只回答"这个样本卡了多少、平均码率多少"，无法回答"从带宽掉下去的那一刻起，
策略多久把档位降到安全区、降之前在空中挂了多久"。而后者才是三种 ABR 策略真正
被区分的地方，也是报告里唯一能站得住的策略结论来源。

两个口径先说清楚：
1. 时间轴对齐：requests.jsonl 的 t_start_ms 以受限服务启动为原点，页面上报的 t
   以页面开始记录为原点，两者差一个几百毫秒到几秒的固定偏移。这里用「页面采样的
   档位 q」与「该时刻最近一条已完成视频请求的 Representation id」做一致率匹配，
   在 ±6s 内穷举偏移量取一致率最高者，避免手工估偏移。
2. 超配（overshoot）定义：档位码率 > 当前链路限速 * tolerance，即这一档在当前
   带宽下根本喂不饱；按采样间隔对超配时段做时间积分。它不是"用户可感知的画质
   损失"，只是策略决策滞后的量化，报告里必须沿用这个措辞。

用法：
    python tools/abr_sandbox/analyze_step.py \
        --rows experiments/w4_abr/w4v2_l4_rows.json \
        --samples experiments/w4_abr/samples \
        --out experiments/w4_abr/w4v2_step.json
"""

import argparse
import json
import re
from pathlib import Path

REP_RE = re.compile(r"stream(\d+)")


def rep_id(path):
    m = REP_RE.search(path or "")
    return int(m.group(1)) if m else None


def load_requests(p):
    rows = []
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            rid = rep_id(d.get("path"))
            if rid is None or d.get("status") != "ok":
                continue
            rows.append({
                "t": (d.get("t_end_ms") or 0) / 1000.0,
                "rep": rid,
                "kbps": d.get("kbps_now"),
            })
    rows.sort(key=lambda r: r["t"])
    return rows


def align_offset(samples, reqs, span=6.0, step=0.02):
    """穷举偏移量，取「采样档位 == 最近已完成请求档位」一致率最高者。"""
    if not samples or not reqs:
        return 0.0, 0.0
    best, best_off = -1.0, 0.0
    t = -span
    while t <= span:
        hit = tot = 0
        j = 0
        for s in samples:
            ts = s["t"] / 1000.0 + t
            while j + 1 < len(reqs) and reqs[j + 1]["t"] <= ts:
                j += 1
            if reqs[j]["t"] > ts:
                continue
            if s.get("q") is None:
                continue
            tot += 1
            if s["q"] == reqs[j]["rep"]:
                hit += 1
        score = hit / tot if tot else -1
        if score > best:
            best, best_off = score, t
        t += step
    return best_off, max(best, 0.0)


def safe_index(ladder_kbps, limit, tol=1.0):
    """在给定链路限速下，码率不超过 limit*tol 的最高档索引。"""
    idx = -1
    for i, k in enumerate(ladder_kbps):
        if k <= limit * tol:
            idx = i
    return idx


def seg_metrics(samples, ladder_kbps, t_from, t_to, limit, tol=1.0):
    """区间内：进入安全档的时刻、超配积分时长、平均档位码率。"""
    if t_to <= t_from:
        return None
    si = safe_index(ladder_kbps, limit, tol)
    first_safe = None
    overshoot = 0.0
    br_sum = 0.0
    dur = 0.0
    play_dur = 0.0
    play_br = 0.0
    prev = None
    prev_playing = False
    for s in samples:
        ts = s["t"] / 1000.0
        if ts < t_from or ts > t_to:
            continue
        q = s.get("q")
        buf = s.get("buf")
        if q is None:
            continue
        playing = buf is not None and buf > 0.05
        if prev is not None:
            dt = ts - prev
            if dt > 0:
                dur += dt
                br_sum += ladder_kbps[q] * dt
                if q > si:
                    overshoot += dt
                # playing_only：只统计 buffer 还有数据、画面在推进的时段，
                # 避免卡顿期间档位指针仍挂在旧档把段均码率抬虚
                if prev_playing:
                    play_dur += dt
                    play_br += ladder_kbps[q] * dt
        prev = ts
        prev_playing = playing
        if first_safe is None and q <= si:
            first_safe = ts
    return {
        "t_from": round(t_from, 2),
        "t_to": round(t_to, 2),
        "safe_index": si,
        "first_safe_s": None if first_safe is None else round(first_safe - t_from, 2),
        "overshoot_ms": round(overshoot * 1000, 1),
        "mean_kbps": round(br_sum / dur, 1) if dur > 0 else None,
        "mean_kbps_playing": round(play_br / play_dur, 1) if play_dur > 0 else None,
        "covered_s": round(dur, 2),
    }


def parse_plan(plan):
    segs = []
    for part in (plan or "").split(","):
        if ":" not in part:
            continue
        t, k = part.split(":", 1)
        segs.append((float(t), float(k)))
    segs.sort()
    return segs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", required=True)
    ap.add_argument("--samples", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--tol", type=float, default=1.0, help="超配判定的宽容系数")
    args = ap.parse_args()

    rows = json.load(open(args.rows, "r", encoding="utf-8"))
    out = {"tol": args.tol, "samples": []}
    for r in rows:
        if not r.get("ok"):
            out["samples"].append({"label": r.get("label"), "ok": False})
            continue
        lab = r["label"]
        rep_p = Path(args.samples) / (lab + ".report.json")
        req_p = Path(args.samples) / (lab + ".requests.jsonl")
        if not rep_p.exists() or not req_p.exists():
            out["samples"].append({"label": lab, "ok": False, "error": "missing sample files"})
            continue
        report = json.load(open(rep_p, "r", encoding="utf-8"))
        samples = [s for s in report.get("samples") or [] if s.get("t") is not None]
        reqs = load_requests(req_p)
        off, score = align_offset(samples, reqs)
        # 页面时间 = 服务端时间 - off
        segs = parse_plan(r.get("kbps_plan"))
        lk = [x["kbps"] for x in report.get("ladder") or []]
        segs_out = []
        for i, (t0, kbps) in enumerate(segs):
            t1 = segs[i + 1][0] if i + 1 < len(segs) else r.get("window_ms", 30000) / 1000.0
            m = seg_metrics(samples, lk, t0 - off, t1 - off, kbps, args.tol)
            if m:
                m["limit_kbps"] = kbps
                segs_out.append(m)
        out["samples"].append({
            "label": lab,
            "ok": True,
            "strategy": r.get("strategy"),
            "link": r.get("link"),
            "offset_s": round(off, 2),
            "align_score": round(score, 3),
            "ladder_kbps": lk,
            "segments": segs_out,
            "stall_total_ms": r.get("stall_total_ms"),
            "avg_bitrate_kbps": r.get("avg_bitrate_kbps"),
            "stall_censored": r.get("stall_censored"),
        })

    # 按 (link, strategy, 段序) 聚合
    agg = {}
    for s in out["samples"]:
        if not s.get("ok"):
            continue
        for i, seg in enumerate(s["segments"]):
            key = "%s_seg%d" % (s["link"], i)
            d = agg.setdefault(key, {"limit_kbps": seg.get("limit_kbps"), "items": {}})
            d["items"].setdefault(s["strategy"], []).append(seg)

    def mean(v):
        v = [x for x in v if x is not None]
        return round(sum(v) / len(v), 1) if v else None

    agg_out = {}
    for key, d in agg.items():
        agg_out[key] = {"limit_kbps": d["limit_kbps"]}
        for strat, items in d["items"].items():
            agg_out[key][strat] = {
                "n": len(items),
                "overshoot_ms_mean": mean([x["overshoot_ms"] for x in items]),
                "first_safe_s_mean": mean([x["first_safe_s"] for x in items]),
                "mean_kbps_mean": mean([x["mean_kbps"] for x in items]),
                "mean_kbps_playing_mean": mean([x["mean_kbps_playing"] for x in items]),
            }
    out["agg"] = agg_out
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    for key in sorted(agg_out):
        print("[%s] limit=%s" % (key, agg_out[key]["limit_kbps"]))
        for strat in ("throughput", "bola", "dynamic"):
            v = agg_out[key].get(strat)
            if not v:
                continue
            print("   %-11s n=%d 降到位=%.2fs 超配=%.0fms 段均码率=%.0f playing=%.0f" % (
                strat, v["n"], v["first_safe_s_mean"] or -1,
                v["overshoot_ms_mean"] or 0, v["mean_kbps_mean"] or 0,
                v["mean_kbps_playing_mean"] or 0))
    print("\n[saved] %s" % args.out)


if __name__ == "__main__":
    main()
