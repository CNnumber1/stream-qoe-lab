#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""batch16_pcap 分析：把 client netns 侧 tcpdump 文本解析成逐连接的时序表。

输入：raw/<tag>__cap.txt（tcpdump -i veth-ns -n -tt -l 输出，抓包点在 netns 侧，
      因此时间戳已包含 netem 下行延迟，等价于 Chrome 侧观测时刻）
输出：summary_pcap.csv

单条连接的可测量量（全部相对该连接 SYN 时刻，单位 ms）：
  syn_to_synack_ms   握手响应到达（单向 delay 的直接体现）
  syn_to_first_up_ms 首个上行带负载包（HTTP 请求发出）
  syn_to_first_dn_ms 首个下行带负载包（响应首字节到达）
  get_to_first_byte_ms = syn_to_first_dn_ms - syn_to_first_up_ms，即一次
                       「请求 → 首字节」被链路延迟加了多少
  syn_to_last_dn_ms  该连接最后一个下行带负载包（传输结束）

role 只是按字节量做的粗分类，不参与统计口径：
  probe  只有握手、零字节（Chrome 的预连接/探测连接）
  page   HTML/JS 等小响应
  media  视频流响应（>10 KB）
  other  其余
"""
import argparse
import csv
import os
import re
import sys

LINE_RE = re.compile(
    r"^(\d+\.\d+) IP (\d+\.\d+\.\d+\.\d+)\.(\d+) > (\d+\.\d+\.\d+\.\d+)\.(\d+): (.*)$"
)
LEN_RE = re.compile(r"length (\d+)")
FLAG_RE = re.compile(r"Flags \[([^\]]*)\]")

CLIENT_PREFIX = "10.9.0.2"


def _role(up_bytes, dn_bytes):
    if dn_bytes == 0:
        return "probe"
    if dn_bytes > 10000:
        return "media"
    if dn_bytes >= 1000:
        return "page"
    return "other"


def parse_capture(path, client_prefix=CLIENT_PREFIX):
    """返回按出现顺序排列的 {conn_key: metrics} 列表。

    连接键取 client 侧四元组端口，使 client -> server 与 server -> client 两个
    方向落到同一条连接上。
    """
    conns = {}
    order = []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = LINE_RE.match(line.strip())
            if not m:
                continue
            ts = float(m.group(1))
            src, sport = m.group(2), int(m.group(3))
            dst, dport = m.group(4), int(m.group(5))
            rest = m.group(6)

            if src.startswith(client_prefix):
                key, direction = (src, sport), "up"
                peer_port = dport
            else:
                key, direction = (dst, dport), "down"
                peer_port = sport

            c = conns.get(key)
            if c is None:
                c = conns[key] = {
                    "client_port": key[1],
                    "server_port": peer_port,
                    "syn_ts": None,
                    "synack_ts": None,
                    "up": [],
                    "down": [],
                }
                order.append(key)

            length = LEN_RE.search(rest)
            length = int(length.group(1)) if length else 0
            flags = FLAG_RE.search(rest)
            flags = flags.group(1) if flags else ""

            if direction == "up" and "S" in flags and c["syn_ts"] is None:
                c["syn_ts"] = ts
            if direction == "down" and "S" in flags and c["synack_ts"] is None:
                c["synack_ts"] = ts
            if length > 0:
                c[direction].append((ts, length))

    rows = []
    for key in order:
        c = conns[key]
        base = c["syn_ts"]
        up_bytes = sum(n for _, n in c["up"])
        dn_bytes = sum(n for _, n in c["down"])
        row = {
            "client_port": c["client_port"],
            "server_port": c["server_port"],
            "syn_ts": c["syn_ts"],
            "first_dn_ts": c["down"][0][0] if c["down"] else None,
            "role": _role(up_bytes, dn_bytes),
            "bytes_up": up_bytes,
            "bytes_down": dn_bytes,
            "pkts_up": len(c["up"]),
            "pkts_down": len(c["down"]),
            "syn_to_synack_ms": "",
            "syn_to_first_up_ms": "",
            "syn_to_first_dn_ms": "",
            "get_to_first_byte_ms": "",
            "syn_to_last_dn_ms": "",
        }
        if base is None:
            rows.append(row)
            continue
        if c["synack_ts"] is not None:
            row["syn_to_synack_ms"] = round(1000 * (c["synack_ts"] - base), 1)
        if c["up"]:
            row["syn_to_first_up_ms"] = round(1000 * (c["up"][0][0] - base), 1)
        if c["down"]:
            row["syn_to_first_dn_ms"] = round(1000 * (c["down"][0][0] - base), 1)
            row["syn_to_last_dn_ms"] = round(1000 * (c["down"][-1][0] - base), 1)
        if c["up"] and c["down"]:
            row["get_to_first_byte_ms"] = round(
                1000 * (c["down"][0][0] - c["up"][0][0]), 1
            )
        rows.append(row)
    return rows


FIELDS = [
    "netem", "conn_index", "client_port", "server_port", "role",
    "bytes_up", "bytes_down", "pkts_up", "pkts_down",
    "syn_to_synack_ms", "syn_to_first_up_ms", "syn_to_first_dn_ms",
    "get_to_first_byte_ms", "syn_to_last_dn_ms",
]


def load_dir(raw_dir):
    """把 raw/<tag>__cap.txt 全部解析，返回汇总行。tag 即 netem 档名。"""
    rows = []
    files = sorted(f for f in os.listdir(raw_dir) if f.endswith("__cap.txt"))
    for name in files:
        tag = name[: -len("__cap.txt")]
        for i, r in enumerate(parse_capture(os.path.join(raw_dir, name)), 1):
            r["netem"] = tag
            r["conn_index"] = i
            rows.append(r)
    return rows


def summarize(rows):
    """按 netem 档汇总 media 连接的关键量（均值/最小/最大）。"""
    out = []
    tags = []
    for r in rows:
        if r["netem"] not in tags:
            tags.append(r["netem"])
    for tag in tags:
        media = [r for r in rows if r["netem"] == tag and r["role"] == "media"]
        gfb = [r["get_to_first_byte_ms"] for r in media if r["get_to_first_byte_ms"] != ""]
        sfu = [r["syn_to_first_up_ms"] for r in media if r["syn_to_first_up_ms"] != ""]
        n_all = len([r for r in rows if r["netem"] == tag])
        n_media = len(media)
        out.append({
            "netem": tag,
            "conns": n_all,
            "media_conns": n_media,
            "media_per_rep": round(n_media / 3.0, 2) if n_media else 0,
            "get_to_first_byte_mean_ms": round(sum(gfb) / len(gfb), 1) if gfb else "",
            "get_to_first_byte_min_ms": min(gfb) if gfb else "",
            "get_to_first_byte_max_ms": max(gfb) if gfb else "",
            "syn_to_first_up_mean_ms": round(sum(sfu) / len(sfu), 1) if sfu else "",
        })
    return out


ALIGN_FIELDS = [
    "netem", "rep", "server_port", "nav_syn_to_t0_ms", "ttff_render_ms",
    "media_first_byte_rel_t0_ms", "media_last_dn_rel_t0_ms", "media_get_rel_t0_ms",
]


def _load_runner_csv(path):
    """读 runner 产出的 stage CSV，按 rep 排序返回 [{rep, ttff_render_ms, nav_to_click_ms}]。"""
    out = []
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            out.append({
                "rep": int(row["rep"]),
                "ttff_render_ms": float(row["ttff_render_ms"]),
                "nav_to_click_ms": float(row["nav_to_click_ms"]),
            })
    out.sort(key=lambda r: r["rep"])
    return out


def align_t0(rows, runner_rows, tag):
    """把抓包时间轴对齐到播放器的 t0（点击时刻），返回逐 rep 分解行。

    对齐方式：同一 rep 内 client 侧最早出现的 SYN 视为导航开始，`t0_abs =
    nav_syn + nav_to_click`。这里假设 navigationStart 与该 SYN 同源，实际可能有
    一条 Chrome 预连接更早发出，因此对齐误差约几十 ms，只用于判断量级，不做精确归因。
    """
    groups = {}
    for r in rows:
        if r["netem"] != tag or not r.get("syn_ts"):
            continue
        groups.setdefault(r["server_port"], []).append(r)
    out = []
    for idx, port in enumerate(sorted(groups)):
        grp = sorted(groups[port], key=lambda r: r["syn_ts"])
        nav_syn = grp[0]["syn_ts"]
        if idx >= len(runner_rows):
            break
        run = runner_rows[idx]
        t0 = nav_syn + run["nav_to_click_ms"] / 1000.0
        media = [r for r in grp if r["role"] == "media"]
        row = {
            "netem": tag,
            "rep": run["rep"],
            "server_port": port,
            "nav_syn_to_t0_ms": round(1000 * (t0 - nav_syn), 1),
            "ttff_render_ms": run["ttff_render_ms"],
            "media_first_byte_rel_t0_ms": "",
            "media_last_dn_rel_t0_ms": "",
            "media_get_rel_t0_ms": "",
        }
        if media:
            m = media[0]
            if m["first_dn_ts"]:
                row["media_first_byte_rel_t0_ms"] = round(1000 * (m["first_dn_ts"] - t0), 1)
            if m["syn_to_last_dn_ms"] != "":
                row["media_last_dn_rel_t0_ms"] = round(
                    1000 * (m["syn_ts"] + m["syn_to_last_dn_ms"] / 1000.0 - t0), 1)
            if m["syn_to_first_up_ms"] != "":
                row["media_get_rel_t0_ms"] = round(
                    1000 * (m["syn_ts"] + m["syn_to_first_up_ms"] / 1000.0 - t0), 1)
        out.append(row)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="batch16 pcap 逐连接时序分析")
    ap.add_argument("--raw", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "raw"))
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "summary_pcap.csv"))
    ap.add_argument("--align-out", default="",
                    help="给定时输出逐 rep 的 t0 对齐表（需 raw/<tag>__<tag>.csv 同目录）")
    args = ap.parse_args(argv)

    rows = load_dir(args.raw)
    if not rows:
        print("no capture found under %s" % args.raw, file=sys.stderr)
        return 1

    with open(args.out, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})

    print("%-14s %6s %8s %8s %10s %10s %10s" % (
        "netem", "conns", "media", "med/rep", "get->1stB", "min", "max"))
    for s in summarize(rows):
        print("%-14s %6d %8d %8s %10s %10s %10s" % (
            s["netem"], s["conns"], s["media_conns"], s["media_per_rep"],
            s["get_to_first_byte_mean_ms"], s["get_to_first_byte_min_ms"],
            s["get_to_first_byte_max_ms"]))
    print("wrote %s (%d rows)" % (args.out, len(rows)))

    if args.align_out:
        align_rows = []
        for tag in [r["netem"] for r in rows]:
            csv_path = os.path.join(args.raw, "%s__%s.csv" % (tag, tag))
            if not os.path.exists(csv_path) or any(a["netem"] == tag for a in align_rows):
                continue
            align_rows.extend(align_t0(rows, _load_runner_csv(csv_path), tag))
        with open(args.align_out, "w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=ALIGN_FIELDS)
            w.writeheader()
            for r in align_rows:
                w.writerow(r)
        print("wrote %s (%d rows)" % (args.align_out, len(align_rows)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
