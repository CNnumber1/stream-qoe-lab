#!/usr/bin/env python3
"""batch18 nav-timing 拆解分析（v0.15）

输入：experiments/batch18_navtiming/raw/ 下由 Linux VM runner 回传的 raw_*.json
输出：nav_breakdown.csv（逐样本）、summary.csv（分档统计）

口径：
  page_load_ms = requestStart + (ttfb - requestStart) + (loadEventEnd - ttfb)
               = req         + up                     + down
  nav_to_click_ms = page_load_ms + load_to_t0_ms
  其中 load_to_t0_ms 是探针固定开销（2x rAF + 300ms 静默），不属网络。
"""
import csv
import glob
import json
import os
import statistics as st

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, "raw")

# 档位 -> delay(ms)，None 表示无 netem
STAGES = {
    "s_ld_d0": 0, "s_ld_d20": 20, "s_ld_d30": 30, "s_ld_d50": 50,
    "s_ld_d80": 80, "s_ld_d100": 100,
    "s_raf_d0": 0, "s_raf_d100": 100,
    "s_nav_d0": 0, "s_nav_d20": 20, "s_nav_d100": 100,
    # batch18d: same media/args, 12 reps per delay point (strengthens the n=4~6 curve)
    "s_l12_d0": 0, "s_l12_d20": 20, "s_l12_d30": 30,
    "s_l12_d50": 50, "s_l12_d80": 80, "s_l12_d100": 100,
}
PROBE_VERSION = {"s_nav_d0": "v1", "s_nav_d20": "v1", "s_nav_d100": "v1",
                 "s_raf_d0": "v2", "s_raf_d100": "v2",
                 "s_ld_d0": "v2", "s_ld_d20": "v2", "s_ld_d30": "v2",
                 "s_ld_d50": "v2", "s_ld_d80": "v2", "s_ld_d100": "v2",
                 "s_l12_d0": "v2", "s_l12_d20": "v2", "s_l12_d30": "v2",
                 "s_l12_d50": "v2", "s_l12_d80": "v2", "s_l12_d100": "v2"}


def rows(raw_dir=None):
    out = []
    for path in sorted(glob.glob(os.path.join(raw_dir or RAW, "*.json"))):
        name = os.path.basename(path)
        if name.startswith("demo_"):
            continue
        stage = name.split("__")[0]
        if stage not in STAGES:
            continue
        rec = json.load(open(path, encoding="utf-8"))
        if not rec.get("ok"):
            continue
        d = rec.get("derived") or {}
        nav = d.get("page_nav") or {}
        load, ttfb, req = d.get("page_load_ms"), d.get("page_ttfb_ms"), nav.get("requestStart")
        up = None if (ttfb is None or req is None) else round(ttfb - req, 2)
        down = None if (load is None or ttfb is None) else round(load - ttfb, 2)
        # 纯链路可归因部分：请求上行 + HTML 下行，剔除 Chrome 侧导航准备
        net_load = None if (up is None or down is None) else round(up + down, 2)
        out.append({
            "stage": stage, "probe_ver": PROBE_VERSION.get(stage, "?"),
            "delay_ms": STAGES[stage],
            "net_load_ms": net_load,
            "ttff_render_ms": d.get("ttff_render_ms"),
            "nav_to_click_ms": d.get("nav_to_click_ms"),
            "page_load_ms": load,
            "req_nav_ms": req,
            "up_ms": up,
            "down_ms": down,
            "probe_leg_ms": d.get("load_to_t0_ms"),
            "raf_gap_ms": d.get("raf_gap_ms"),
            "raf2_to_t0_ms": d.get("raf2_to_t0_ms"),
            "e2e_ms": None if (d.get("nav_to_click_ms") is None or d.get("ttff_render_ms") is None)
                     else round(d["nav_to_click_ms"] + d["ttff_render_ms"], 2),
        })
    return out


def mean(rs, key):
    v = [r[key] for r in rs if r[key] is not None]
    return round(st.mean(v), 2) if v else None


def sd(rs, key):
    v = [r[key] for r in rs if r[key] is not None]
    return round(st.pstdev(v), 2) if v else None


def pct(rs, key, p):
    v = sorted(r[key] for r in rs if r[key] is not None)
    if not v:
        return None
    k = (len(v) - 1) * p
    i = int(k)
    return round(v[i] if i == len(v) - 1 else v[i] + (v[i + 1] - v[i]) * (k - i), 2)


def linfit(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    icpt = my - slope * mx
    ss_res = sum((y - (icpt + slope * x)) ** 2 for x, y in zip(xs, ys))
    ss_tot = sum((y - my) ** 2 for y in ys)
    return slope, icpt, (1 - ss_res / ss_tot if ss_tot else None)


def main():
    all_rows = rows()
    # 只取 v2 探针且走完整 delay 扫描的档位做曲线
    curve = [r for r in all_rows if r["probe_ver"] == "v2" and r["stage"].startswith("s_ld_")]
    curve12 = [r for r in all_rows if r["probe_ver"] == "v2" and r["stage"].startswith("s_l12_")]

    with open(os.path.join(HERE, "nav_breakdown.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        for r in sorted(all_rows, key=lambda x: (x["stage"], x["ttff_render_ms"] or 0)):
            w.writerow(r)

    keys = ["ttff_render_ms", "nav_to_click_ms", "page_load_ms", "req_nav_ms", "up_ms",
            "down_ms", "net_load_ms", "probe_leg_ms", "e2e_ms"]
    with open(os.path.join(HERE, "summary.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["stage", "probe_ver", "delay_ms", "n"] +
                   ["%s_%s" % (k, s) for k in keys for s in ("mean", "sd", "p50", "p90")])
        for stage in STAGES:
            rs = [r for r in all_rows if r["stage"] == stage]
            if not rs:
                continue
            line = [stage, PROBE_VERSION[stage], STAGES[stage], len(rs)]
            for k in keys:
                line += [mean(rs, k), sd(rs, k), pct(rs, k, 0.5), pct(rs, k, 0.9)]
            w.writerow(line)

    def report(tag, stages, cs):
        print("")
        print("=== %s  n_total=%d ===" % (tag, len(cs)))
        for stage in stages:
            rs = [r for r in cs if r["stage"] == stage]
            if not rs:
                continue
            print("%-10s n=%2d load=%6.1f(sd%5.1f) req=%6.1f up=%6.1f down=%6.1f net=%6.1f probe=%6.1f nav=%6.1f ttff=%7.1f" % (
                stage, len(rs), mean(rs, "page_load_ms"), sd(rs, "page_load_ms"), mean(rs, "req_nav_ms"),
                mean(rs, "up_ms"), mean(rs, "down_ms"), mean(rs, "net_load_ms"),
                mean(rs, "probe_leg_ms"), mean(rs, "nav_to_click_ms"), mean(rs, "ttff_render_ms")))
        for k in ["page_load_ms", "req_nav_ms", "up_ms", "down_ms", "net_load_ms",
                  "ttff_render_ms", "nav_to_click_ms", "probe_leg_ms", "e2e_ms"]:
            pts = [(r["delay_ms"], r[k]) for r in cs if r[k] is not None]
            if len(pts) > 2:
                sl, ic, r2 = linfit([q[0] for q in pts], [q[1] for q in pts])
                print("  %-15s slope=%.3f  icpt=%8.1f  R2=%.4f  n=%d" % (k, sl, ic, r2, len(pts)))

    print("samples=%d  curve18=%d  curve12=%d" % (len(all_rows), len(curve), len(curve12)))
    report("batch18 (n=4~6 per point)", ["s_ld_d0", "s_ld_d20", "s_ld_d30", "s_ld_d50", "s_ld_d80", "s_ld_d100"], curve)
    report("batch18d (n=12 per point)", ["s_l12_d0", "s_l12_d20", "s_l12_d30", "s_l12_d50", "s_l12_d80", "s_l12_d100"], curve12)


if __name__ == "__main__":
    main()
