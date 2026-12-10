"""v0.13 batch16_pcap 抓包解析的口径测试。

钉住五件事：
1. 双向包按 client 侧四元组归到同一条连接（`parse_capture`）。
2. `role` 三分法：零字节 = probe，>10 KB = media，其余小响应 = page。
3. `get_to_first_byte_ms` = 首个下行负载 − 首个上行负载，即一次「请求 → 首字节」
   被链路延迟加了多少（batch16 用它证明 netem 单向 delay 贡献 1×delay 而非 2×）。
4. 没有 SYN 的残缺连接不能让解析崩掉，时序字段必须留空。
5. `summarize` 的 media_per_rep 与 get_to_first_byte 均值口径。

对应 `experiments/batch16_pcap/analyze_pcap.py`，结论见 `docs/FINDINGS_v0.13.md`。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOD = ROOT / "experiments" / "batch16_pcap" / "analyze_pcap.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("analyze_pcap_b16", MOD)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load_module()

CAP = """\
1000.000000 IP 10.9.0.2.50000 > 10.9.0.1.18700: Flags [S], seq 1, win 64240, length 0
1000.100000 IP 10.9.0.1.18700 > 10.9.0.2.50000: Flags [S.], seq 2, ack 2, win 65160, length 0
1000.100200 IP 10.9.0.2.50000 > 10.9.0.1.18700: Flags [.], ack 2, win 502, length 0
1000.100500 IP 10.9.0.2.50000 > 10.9.0.1.18700: Flags [P.], seq 2:400, ack 2, length 398
1000.200000 IP 10.9.0.1.18700 > 10.9.0.2.50000: Flags [P.], seq 2:1402, ack 400, length 1400
1000.200300 IP 10.9.0.2.50000 > 10.9.0.1.18700: Flags [.], ack 1402, win 502, length 0
1003.500000 IP 10.9.0.1.18700 > 10.9.0.2.50000: Flags [P.], seq 1402:2802, ack 400, length 1400
1003.900000 IP 10.9.0.1.18700 > 10.9.0.2.50000: Flags [P.], seq 2802:4202, ack 400, length 1400
"""


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_bidirectional_packets_merge_into_one_connection(tmp_path):
    rows = mod.parse_capture(str(_write(tmp_path, "a.txt", CAP)))
    assert len(rows) == 1
    r = rows[0]
    assert r["client_port"] == 50000
    assert r["bytes_up"] == 398
    assert r["bytes_down"] == 4200
    assert r["pkts_up"] == 1
    assert r["pkts_down"] == 3


def test_role_classification():
    assert mod._role(0, 0) == "probe"
    assert mod._role(398, 4200) == "page"
    assert mod._role(391, 35865) == "media"
    assert mod._role(1200, 120) == "other"


def test_get_to_first_byte_is_one_downlink_segment(tmp_path):
    r = mod.parse_capture(str(_write(tmp_path, "a.txt", CAP)))[0]
    assert r["syn_to_synack_ms"] == 100.0
    assert r["syn_to_first_up_ms"] == 100.5
    assert r["syn_to_first_dn_ms"] == 200.0
    assert abs(r["get_to_first_byte_ms"] - 99.5) < 1e-9
    assert r["syn_to_last_dn_ms"] == 3900.0


def test_connection_without_syn_keeps_fields_blank(tmp_path):
    text = "1000.000000 IP 10.9.0.1.18700 > 10.9.0.2.50001: Flags [P.], seq 1:101, ack 1, length 100\n"
    r = mod.parse_capture(str(_write(tmp_path, "b.txt", text)))[0]
    assert r["bytes_down"] == 100
    assert r["syn_to_synack_ms"] == ""
    assert r["get_to_first_byte_ms"] == ""


MEDIA_CAP = """\
2000.000000 IP 10.9.0.2.60000 > 10.9.0.1.18702: Flags [S], seq 1, win 64240, length 0
2000.100000 IP 10.9.0.1.18702 > 10.9.0.2.60000: Flags [S.], seq 2, ack 2, win 65160, length 0
2000.100400 IP 10.9.0.2.60000 > 10.9.0.1.18702: Flags [P.], seq 2:393, ack 2, length 391
2000.200000 IP 10.9.0.1.18702 > 10.9.0.2.60000: Flags [P.], seq 2:1402, ack 393, length 1400
2000.300000 IP 10.9.0.1.18702 > 10.9.0.2.60000: Flags [P.], seq 1402:2802, ack 393, length 1400
2001.300000 IP 10.9.0.1.18702 > 10.9.0.2.60000: Flags [P.], seq 2802:4202, ack 393, length 1400
2002.300000 IP 10.9.0.1.18702 > 10.9.0.2.60000: Flags [P.], seq 4202:5602, ack 393, length 1400
2003.300000 IP 10.9.0.1.18702 > 10.9.0.2.60000: Flags [P.], seq 5602:7002, ack 393, length 1400
2004.300000 IP 10.9.0.1.18702 > 10.9.0.2.60000: Flags [P.], seq 7002:8402, ack 393, length 1400
2005.300000 IP 10.9.0.1.18702 > 10.9.0.2.60000: Flags [P.], seq 8402:9802, ack 393, length 1400
2006.300000 IP 10.9.0.1.18702 > 10.9.0.2.60000: Flags [P.], seq 9802:11202, ack 393, length 1400
"""


def test_summarize_media_per_rep_and_mean(tmp_path):
    _write(tmp_path, "s_cap_d0__cap.txt", CAP)
    _write(tmp_path, "s_cap_d100__cap.txt", MEDIA_CAP + MEDIA_CAP.replace("60000", "60001"))
    rows = mod.load_dir(str(tmp_path))
    assert {r["netem"] for r in rows} == {"s_cap_d0", "s_cap_d100"}

    s = mod.summarize(rows)
    assert [x["netem"] for x in s] == ["s_cap_d0", "s_cap_d100"]

    # d0 档只有一条 page 连接，没有 media 连接
    assert s[0]["conns"] == 1
    assert s[0]["media_conns"] == 0
    assert s[0]["media_per_rep"] == 0
    assert s[0]["get_to_first_byte_mean_ms"] == ""

    # d100 档有两条 media 连接，每条都是 1×delay 的「请求 -> 首字节」
    assert s[1]["media_conns"] == 2
    assert abs(s[1]["media_per_rep"] - 0.67) < 1e-9
    assert abs(s[1]["get_to_first_byte_mean_ms"] - 99.6) < 1e-9
