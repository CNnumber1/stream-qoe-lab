# -*- coding: utf-8 -*-
"""RTSP over UDP 丢包中继的语义测试。

为什么要测这些：
- B5（真实丢包）的全部结论都建立在「中继确实改写了 client_port / server_port，
  确实只丢了 RTP、确实没丢 RTCP，实测丢包率接近配置值」这几条前提上。
  这些前提如果只写在文档里，等于没有证据；这里把它们变成可回归的断言。
- 丢包率用固定种子的合成包流验证：既要「近似配置值」，也要「可复现」。
"""

import random

import pytest

import rtsp_udp_relay as relay


# ---------------------------------------------------------------- 报文拆分

def test_split_and_join_roundtrip_with_body():
    raw = (b"SETUP rtsp://127.0.0.1/live/track1 RTSP/1.0\r\n"
           b"CSeq: 3\r\n"
           b"Transport: RTP/AVP;unicast;client_port=49152-49153\r\n"
           b"Content-Length: 5\r\n\r\n"
           b"hello")
    head, body = relay.split_message(raw)
    assert body == b"hello"
    assert head.startswith("SETUP rtsp://")
    assert relay.join_message(head, body) == raw


def test_split_message_without_terminator_is_tolerated():
    """连接被中途掐断时可能拿到半条报文，不能直接抛异常。"""
    head, body = relay.split_message(b"RTSP/1.0 200 OK\r\nCSeq: 1")
    assert body == b""
    assert head.startswith("RTSP/1.0 200 OK")


def test_request_response_classification():
    req = "SETUP rtsp://127.0.0.1/live/track1 RTSP/1.0\r\nCSeq: 3"
    resp = "RTSP/1.0 200 OK\r\nCSeq: 3\r\nTransport: RTP/AVP;unicast"
    assert relay.is_request(req) and not relay.is_response(req)
    assert relay.is_response(resp) and not relay.is_request(resp)
    assert relay.method_of(req) == "SETUP"
    assert relay.status_of(resp) == 200
    assert relay.cseq_of(req) == "3"


# ---------------------------------------------------------------- 端口改写

SETUP_REQ = ("SETUP rtsp://127.0.0.1:8555/live/track1 RTSP/1.0\r\n"
             "CSeq: 3\r\n"
             "User-Agent: Lavf61.1.100\r\n"
             "Transport: RTP/AVP;unicast;client_port=49152-49153\r\n"
             "Session: 12345678")


def test_parse_client_ports():
    assert relay.parse_client_ports(SETUP_REQ) == (49152, 49153)


def test_parse_client_ports_without_transport_returns_none():
    assert relay.parse_client_ports("OPTIONS rtsp://127.0.0.1/live RTSP/1.0\r\nCSeq: 1") is None


def test_rewrite_client_port_request_keeps_other_fields():
    new_head, orig = relay.rewrite_client_port_request(SETUP_REQ, 40000)
    assert orig == (49152, 49153)                       # 客户端真实端口被记住
    assert "client_port=40000-40001" in new_head        # 服务端只会看到中继端口
    assert "client_port=49152" not in new_head
    assert "CSeq: 3" in new_head and "User-Agent: Lavf61.1.100" in new_head
    assert "Session: 12345678" in new_head
    assert relay.method_of(new_head) == "SETUP"         # 首行不能被改写破坏


def test_rewrite_server_port_response_restores_client_port():
    resp = ("RTSP/1.0 200 OK\r\n"
            "CSeq: 3\r\n"
            "Transport: RTP/AVP;unicast;client_port=40000-40001;server_port=62000-62001;ssrc=ABCD1234\r\n"
            "Session: 12345678")
    new_head, server_ports = relay.rewrite_server_port_response(resp, 41000, (49152, 49153))
    assert server_ports == (62000, 62001)
    transport = relay.header_value(new_head, "Transport")
    assert "server_port=41000-41001" in transport       # 客户端 RTCP 打到中继
    assert "client_port=49152-49153" in transport       # 客户端看到自己声明的端口
    assert "ssrc=ABCD1234" in transport                 # 其它参数不得丢失


def test_rewrite_is_idempotent_on_multiple_headers():
    head = "SETUP rtsp://x/1 RTSP/1.0\r\nTransport: RTP/AVP;unicast;client_port=1000-1001"
    once, _ = relay.rewrite_client_port_request(head, 2000)
    twice, orig = relay.rewrite_client_port_request(once, 3000)
    assert orig == (2000, 2001)          # 第二次看到的是中继端口，属预期
    assert once.count("Transport:") == 1
    assert twice.count("Transport:") == 1


# ---------------------------------------------------------------- RTP / RTCP 判定

def _rtp(seq: int, pt: int = 96, payload: bytes = b"x" * 1000) -> bytes:
    return bytes([0x80, pt]) + seq.to_bytes(2, "big") + b"\x00" * 8 + payload


def _rtcp(pt: int = 200) -> bytes:
    return bytes([0x80, pt]) + b"\x00\x06" + b"\x00" * 20


def test_is_rtcp_distinguishes_rtp_and_rtcp():
    assert not relay.is_rtcp(_rtp(1, 96))
    assert not relay.is_rtcp(_rtp(1, 127))
    for pt in (200, 201, 202, 203, 204):
        assert relay.is_rtcp(_rtcp(pt))
    assert not relay.is_rtcp(b"")           # 空包不能崩
    assert not relay.is_rtcp(b"\x00\x00")   # 非 RTP 版本号


# ---------------------------------------------------------------- 序号统计

def test_seq_summary_reports_zero_loss_for_consecutive_packets():
    st = relay.new_seq_state()
    for seq in range(100, 200):
        relay.update_seq_state(st, seq)
    summary = relay.seq_summary(st)
    assert summary["expected_by_seq"] == 100
    assert summary["lost_by_seq"] == 0
    assert summary["loss_pct_by_seq"] == 0.0


def test_seq_summary_counts_gaps_as_loss():
    st = relay.new_seq_state()
    for seq in [100, 101, 104, 105]:     # 102、103 被丢掉
        relay.update_seq_state(st, seq)
    summary = relay.seq_summary(st)
    assert summary["expected_by_seq"] == 6
    assert summary["lost_by_seq"] == 2
    assert summary["loss_pct_by_seq"] == pytest.approx(33.333, abs=0.01)


def test_seq_summary_survives_wraparound():
    st = relay.new_seq_state()
    for seq in [65534, 65535, 0, 1]:
        relay.update_seq_state(st, seq)
    summary = relay.seq_summary(st)
    assert summary["expected_by_seq"] == 4
    assert summary["lost_by_seq"] == 0


def test_out_of_order_packets_are_not_silently_counted_as_received():
    """乱序只计入 out_of_order，不算 received——这一局限在文档里有明说，此处固化行为。"""
    st = relay.new_seq_state()
    for seq in [100, 102, 101]:
        relay.update_seq_state(st, seq)
    summary = relay.seq_summary(st)
    assert summary["out_of_order_or_dup"] == 1
    assert summary["received_by_seq"] == 2   # 100、102
    assert summary["lost_by_seq"] == 1       # 101 被判为丢失（实际是乱序）


# ---------------------------------------------------------------- 丢包行为

class _FakeTransport:
    def __init__(self):
        self.sent = []

    def sendto(self, data, addr):
        self.sent.append((data, addr))


def _session(client_ports=(49152, 49153)):
    return relay.Session(1, ("127.0.0.1", 50000), client_ports)


def _run_stream(loss: float, seed: int, n: int = 2000):
    sess = _session()
    proto = relay._RtpFromServer(sess, loss, random.Random(seed), 0.0)
    proto.transport = _FakeTransport()
    for i in range(n):
        proto.datagram_received(_rtp(i % 65536), ("127.0.0.1", 62000))
    return sess, proto


def test_zero_loss_forwards_everything_to_client_rtp_port():
    sess, proto = _run_stream(0.0, 1)
    assert sess.stats["rtp_recv_packets"] == 2000
    assert sess.stats["rtp_dropped_packets"] == 0
    assert sess.stats["rtp_forwarded_packets"] == 2000
    assert all(addr == ("127.0.0.1", 49152) for _, addr in proto.transport.sent)


def test_configured_loss_rate_is_approximated_in_practice():
    """配置 3% 要真的丢出约 3%，而不是「配置写进了 stats 就算生效」。"""
    sess, _ = _run_stream(0.03, 20261210, n=20000)
    observed = sess.stats["rtp_dropped_packets"] / sess.stats["rtp_recv_packets"]
    assert 0.025 <= observed <= 0.035
    assert sess.stats["rtp_dropped_packets"] + sess.stats["rtp_forwarded_packets"] == 20000


def test_loss_is_reproducible_with_same_seed():
    a, _ = _run_stream(0.03, 42, n=5000)
    b, _ = _run_stream(0.03, 42, n=5000)
    assert a.stats["rtp_dropped_packets"] == b.stats["rtp_dropped_packets"]


def test_rtcp_is_never_dropped_even_under_heavy_loss():
    """RTCP 无条件转发：丢 RTCP 是另一种劣化，本版本不做，必须显式保证。"""
    sess = _session()
    proto = relay._RtpFromServer(sess, 1.0, random.Random(7), 0.0)   # 100% 丢 RTP
    proto.transport = _FakeTransport()
    for _ in range(10):
        proto.datagram_received(_rtcp(200), ("127.0.0.1", 62000))
    assert sess.stats["rtcp_s2c_packets"] == 10
    assert [addr for _, addr in proto.transport.sent] == [("127.0.0.1", 49153)] * 10


def test_drop_histogram_is_recorded_for_verifiability():
    sess, _ = _run_stream(0.5, 3, n=200)
    assert sess.stats["drop_by_second"]           # 至少有记录
    assert sum(sess.stats["drop_by_second"].values()) == sess.stats["rtp_dropped_packets"]


# ---------------------------------------------------------------- 配置口径

def test_loss_pct_is_percent_only_without_guessing():
    """
    丢包率口径唯一：入参永远是百分数。3 → 3%，0.5 → 0.5%。
    这里钉死 1.0 的语义：1% 而不是 100%——v0.6 首跑就是因为「>1 当百分数、
    否则当小数」的猜测把 1% 变成 100%，整批实验全黑屏。
    """
    assert relay.RtspUdpRelay(1, "127.0.0.1", 2, 3, 0).loss == pytest.approx(0.03)
    assert relay.RtspUdpRelay(1, "127.0.0.1", 2, 1.0, 0).loss == pytest.approx(0.01)
    assert relay.RtspUdpRelay(1, "127.0.0.1", 2, 0.5, 0).loss == pytest.approx(0.005)
    assert relay.RtspUdpRelay(1, "127.0.0.1", 2, 0, 0).loss == 0.0
    # 越界值夹紧，不允许出现 >100% 或负数这种物理上无意义的配置
    assert relay.RtspUdpRelay(1, "127.0.0.1", 2, 250, 0).loss == 1.0
    assert relay.RtspUdpRelay(1, "127.0.0.1", 2, -5, 0).loss == 0.0


def test_stats_dict_declares_loss_scope_honestly():
    r = relay.RtspUdpRelay(8555, "127.0.0.1", 8554, 3, 20261210)
    d = r.to_dict()
    assert d["applied"]["loss_pct"] == 3.0
    assert d["applied"]["loss_supported"] is True
    assert "RTP" in d["applied"]["loss_scope"]
    assert d["applied"]["seed"] == 20261210
    assert d["totals"]["effective_loss_pct"] is None      # 无流量时不能编造数值
