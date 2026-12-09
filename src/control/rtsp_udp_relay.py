"""
Stream QoE Lab - RTSP over UDP 丢包中继 (v0.1)

为什么需要它（v0.5 遗留缺口的直接补法）
------------------------------------------------
netem_proxy.py 是纯 TCP 字节流代理：TCP 上「丢字节」会破坏流、丢段由内核重传，
所以它只能做延迟/抖动/限速，代码里一直写着 loss_supported=False。
要让「丢包」成为**可核验的实验条件**，必须让 RTP 走 UDP，并在 UDP 路径上按概率丢弃。

实现原理（RTSP 应用层代理 + UDP 中继）
------------------------------------------------
1. 客户端把 RTSP 信令连到本中继的 TCP 端口，中继再建一条到 MediaMTX 的 TCP 连接；
2. 客户端 SETUP 时声明 `Transport: RTP/AVP;unicast;client_port=A-B`，
   中继把 `client_port` 改写成自己的 RTP 监听端口 `RP-RP+1`，MediaMTX 于是把 RTP/RTCP
   发给中继而不是客户端；
3. 中继收到 RTP 后按概率丢弃，其余原样转发给客户端真实端口 A；
4. 中继同时把服务端响应里的 `server_port` 改写成自己的端口 `SP-SP+1`，
   客户端发的 RTCP 经中继回送 MediaMTX（不改写会让 RTCP 源端口与 UDP 会话不符，
   MediaMTX 可能提前结束该会话）。

诚实边界（写进结论时必须保留）
------------------------------------------------
- 只丢 RTP 数据包，**不丢 RTCP**；丢 RTCP 是另一种劣化，本版本未实现；
- 丢包粒度是单个 RTP 包、均匀独立随机，**不模拟突发丢弃(burst)与重排序**；
- 中继统计的「收到 / 丢弃 / 转发」是中继侧事实，证明的是**实验条件真的生效**；
  客户端最终表现仍以 frames.csv、解码错误、窗口帧率为准，两者不互相替代；
- 丢包率配置值与实测生效值可能因「服务端侧提前丢帧」而不同，两者都要记录。

用法:
  python src/control/rtsp_udp_relay.py --listen 8555 --upstream 8554 \
      --loss-pct 0.03 --seed 20261210 --stats-file experiments/x/relay_stats.json
"""

import argparse
import asyncio
import json
import random
import re
import socket
import time
from pathlib import Path

# ---------------------------------------------------------------- RTSP 文本处理

CLIENT_PORT_RE = re.compile(r"client_port=(\d+)(?:-(\d+))?")
SERVER_PORT_RE = re.compile(r"server_port=(\d+)(?:-(\d+))?")


def split_message(raw: bytes) -> tuple[str, bytes]:
    """把一条 RTSP 报文拆成 (头部文本, 体)。头部不含结尾空行，保留各头部顺序。"""
    idx = raw.find(b"\r\n\r\n")
    if idx < 0:
        return raw.decode("latin-1"), b""
    return raw[:idx].decode("latin-1"), raw[idx + 4:]


def join_message(head: str, body: bytes) -> bytes:
    return head.encode("latin-1") + b"\r\n\r\n" + body


def first_line(head: str) -> str:
    return head.split("\r\n", 1)[0]


def is_response(head: str) -> bool:
    return first_line(head).upper().startswith("RTSP/")


def is_request(head: str) -> bool:
    return not is_response(head)


def method_of(head: str) -> str:
    line = first_line(head)
    return line.split(" ", 1)[0].upper() if " " in line else ""


def status_of(head: str) -> int | None:
    parts = first_line(head).split(" ")
    if len(parts) >= 2 and parts[1].isdigit():
        return int(parts[1])
    return None


def header_value(head: str, name: str) -> str | None:
    name = name.lower()
    for line in head.split("\r\n")[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            if k.strip().lower() == name:
                return v.strip()
    return None


def set_header(head: str, name: str, value: str) -> str:
    """替换（不存在则插入）某个头部，其余头部原样保留。"""
    lines = head.split("\r\n")
    out = [lines[0]]
    replaced = False
    for line in lines[1:]:
        if ":" in line and line.split(":", 1)[0].strip().lower() == name.lower():
            if not replaced:
                out.append(f"{name}: {value}")
                replaced = True
            # 同名重复头部丢弃旧的，只保留改写后的那一条
        else:
            out.append(line)
    if not replaced:
        out.append(f"{name}: {value}")
    return "\r\n".join(out)


def cseq_of(head: str) -> str | None:
    return header_value(head, "CSeq")


def parse_client_ports(head: str) -> tuple[int, int] | None:
    """从 SETUP 请求的 Transport 头里取出客户端声明的 (RTP, RTCP) 端口。"""
    transport = header_value(head, "Transport")
    if not transport:
        return None
    m = CLIENT_PORT_RE.search(transport)
    if not m:
        return None
    c0 = int(m.group(1))
    c1 = int(m.group(2)) if m.group(2) else c0 + 1
    return c0, c1


def rewrite_client_port_request(head: str, relay_port: int) -> tuple[str, tuple[int, int] | None]:
    """
    SETUP 请求：把客户端的 client_port 换成中继的监听端口。
    返回 (改写后的头部, (客户端原始 RTP 端口, 原始 RTCP 端口))；无 Transport 时返回 None。
    """
    transport = header_value(head, "Transport")
    if not transport:
        return head, None
    m = CLIENT_PORT_RE.search(transport)
    if not m:
        return head, None
    c0 = int(m.group(1))
    c1 = int(m.group(2)) if m.group(2) else c0 + 1
    new_transport = CLIENT_PORT_RE.sub(f"client_port={relay_port}-{relay_port + 1}", transport, count=1)
    return set_header(head, "Transport", new_transport), (c0, c1)


def rewrite_server_port_response(head: str, relay_port: int,
                                 client_ports: tuple[int, int] | None
                                 ) -> tuple[str, tuple[int, int] | None]:
    """
    SETUP 响应：把 server_port 换成中继的转发端口；同时把 client_port 还原成客户端真实端口
    （MediaMTX 会在响应里回显我们改过的 client_port，客户端若做一致性检查会看到自己的值）。
    返回 (改写后的头部, (服务端原始 RTP 端口, 原始 RTCP 端口))。
    """
    transport = header_value(head, "Transport")
    if not transport:
        return head, None
    new_transport = transport
    server_ports = None
    m = SERVER_PORT_RE.search(new_transport)
    if m:
        s0 = int(m.group(1))
        s1 = int(m.group(2)) if m.group(2) else s0 + 1
        server_ports = (s0, s1)
        new_transport = SERVER_PORT_RE.sub(f"server_port={relay_port}-{relay_port + 1}",
                                          new_transport, count=1)
    if client_ports is not None:
        new_transport = CLIENT_PORT_RE.sub(
            f"client_port={client_ports[0]}-{client_ports[1]}", new_transport, count=1)
    return set_header(head, "Transport", new_transport), server_ports


# ---------------------------------------------------------------- RTP 判定与序号统计

def is_rtcp(data: bytes) -> bool:
    """RFC 5761 载荷类型区间判定：PT 200~204 为 RTCP，其余按 RTP 数据包处理。"""
    if len(data) < 2:
        return False
    if not (128 <= data[0] <= 191):
        return False
    return 192 <= data[1] <= 223


def new_seq_state() -> dict:
    return {"base_ext": None, "max_ext": None, "cycles": 0,
            "received": 0, "out_of_order": 0, "last_seq": None}


def update_seq_state(st: dict, seq: int) -> None:
    """
    按 RFC3550 附录 A.1 的简化版本累计序号（16bit 回绕用 cycles 扩展）。
    注意：乱序/重复包只计 out_of_order，不计入 received，
    因此「expected - received」在乱序场景会**高估**丢失；本实验在回环上按序到达，影响可忽略，
    但写结论时不能把它当成通用正确的丢包算法。
    """
    if st["max_ext"] is None:
        st["base_ext"] = seq
        st["max_ext"] = seq
        st["received"] = 1
        st["last_seq"] = seq
        return
    last = st["last_seq"]
    if seq < last and last - seq > 32768:
        st["cycles"] += 1
    elif seq > last and seq - last > 32768:
        st["cycles"] -= 1
    ext = seq + st["cycles"] * 65536
    st["last_seq"] = seq
    if ext > st["max_ext"]:
        st["max_ext"] = ext
        st["received"] += 1
    else:
        st["out_of_order"] += 1


def seq_summary(st: dict) -> dict:
    if st["max_ext"] is None:
        return {"expected_by_seq": 0, "received_by_seq": 0, "lost_by_seq": 0,
                "loss_pct_by_seq": None, "out_of_order_or_dup": 0}
    expected = st["max_ext"] - st["base_ext"] + 1
    lost = max(expected - st["received"], 0)
    return {
        "expected_by_seq": expected,
        "received_by_seq": st["received"],
        "lost_by_seq": lost,
        "loss_pct_by_seq": round(lost / expected * 100, 3) if expected else None,
        "out_of_order_or_dup": st["out_of_order"],
    }


# ---------------------------------------------------------------- 中继本体

class Session:
    """
    一条 SETUP 协商出来的 RTP/RTCP 会话。

    端口拓扑（四端点，缺一不可）：
        A 侧 = MediaMTX 眼中的「客户端端口」= 中继自己绑的接收端口
            A.rtp  ← MediaMTX RTP   → 按概率丢包 → 客户端 client_port[0]
            A.rtcp ← MediaMTX RTCP  → 原样转发   → 客户端 client_port[1]
        B 侧 = 客户端眼中的「服务端端口」= 中继自己绑的上行发送端口
            B.rtcp ← 客户端 RTCP    → 原样转发   → MediaMTX server_port[1]
            B.rtp  预留（本项目只做 play，客户端不发 RTP；仍计数以免静默丢弃）

    为什么必须四端点：只用两个端口的话，MediaMTX 的 RTCP 和客户端的 RTCP 会落到同一个
    socket 上，两个方向无法区分，也就无法证明「丢的只有 RTP」。
    """

    def __init__(self, index: int, client_addr: tuple[str, int],
                 client_ports: tuple[int, int]):
        self.index = index
        self.client_host = client_addr[0]
        self.client_ports = client_ports
        self.server_ports: tuple[int, int] | None = None
        # A 侧（下行，MediaMTX → 客户端）
        self.relay_rtp_port: int | None = None
        self.relay_rtcp_port: int | None = None
        # B 侧（上行，客户端 → MediaMTX）
        self.relay_server_rtp_port: int | None = None
        self.relay_server_rtcp_port: int | None = None
        self.transports = []           # 4 个 UDP transport，统一关闭
        self.seq = new_seq_state()
        self.stats = {
            "index": index,
            "client_rtp_port": client_ports[0],
            "client_rtcp_port": client_ports[1],
            "server_rtp_port": None,
            "server_rtcp_port": None,
            "relay_rtp_port": None,
            "relay_rtcp_port": None,
            "relay_server_rtp_port": None,
            "relay_server_rtcp_port": None,
            "rtp_recv_packets": 0,
            "rtp_recv_bytes": 0,
            "rtp_dropped_packets": 0,
            "rtp_dropped_bytes": 0,
            "rtp_forwarded_packets": 0,
            "rtp_forwarded_bytes": 0,
            "rtcp_s2c_packets": 0,
            "rtcp_s2c_bytes": 0,
            "rtcp_c2s_packets": 0,
            "rtcp_c2s_bytes": 0,
            "client_rtp_packets_unexpected": 0,
            "drop_by_second": {},
            "first_rtp_ms": None,
            "last_rtp_ms": None,
        }

    def to_dict(self) -> dict:
        d = dict(self.stats)
        # 序号统计只覆盖「MediaMTX → 中继」这一段（回环上应为 0 丢），
        # 因此统一加 ingress_ 前缀，避免被读成「客户端侧丢包」；
        # 中继自己制造的丢包看 rtp_dropped_packets / effective_loss_pct。
        d.update({"ingress_" + k: v for k, v in seq_summary(self.seq).items()})
        d["server_rtp_port"] = self.server_ports[0] if self.server_ports else None
        d["server_rtcp_port"] = self.server_ports[1] if self.server_ports else None
        return d

    @property
    def rtp_transport(self):
        return self.transports[0] if self.transports else None

    @property
    def rtcp_transport(self):
        return self.transports[1] if self.transports else None


class _RtpFromServer(asyncio.DatagramProtocol):
    """A.rtp：收 MediaMTX 的 RTP，按概率丢包后转发给客户端 client_port[0]。"""

    def __init__(self, session: Session, loss: float, rng: random.Random, t0: float):
        self.session = session
        self.loss = loss
        self.rng = rng
        self.t0 = t0
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data: bytes, addr):
        s = self.session.stats
        now_ms = round((time.monotonic() - self.t0) * 1000, 2)
        if is_rtcp(data):
            # 理论上 RTCP 应该落在 A.rtcp 上；兜底不丢，避免"因为走错端口所以看起来没丢"
            s["rtcp_s2c_packets"] += 1
            s["rtcp_s2c_bytes"] += len(data)
            self.transport.sendto(data, (self.session.client_host, self.session.client_ports[1]))
            return
        if s["first_rtp_ms"] is None:
            s["first_rtp_ms"] = now_ms
        s["last_rtp_ms"] = now_ms
        s["rtp_recv_packets"] += 1
        s["rtp_recv_bytes"] += len(data)
        if len(data) >= 4:
            update_seq_state(self.session.seq, (data[2] << 8) | data[3])
        if self.loss > 0 and self.rng.random() < self.loss:
            s["rtp_dropped_packets"] += 1
            s["rtp_dropped_bytes"] += len(data)
            sec = str(int((now_ms or 0) // 1000))
            s["drop_by_second"][sec] = s["drop_by_second"].get(sec, 0) + 1
            return
        s["rtp_forwarded_packets"] += 1
        s["rtp_forwarded_bytes"] += len(data)
        self.transport.sendto(data, (self.session.client_host, self.session.client_ports[0]))


class _RtcpFromServer(asyncio.DatagramProtocol):
    """A.rtcp：收 MediaMTX 的 RTCP（SR/SDES），原样转发给客户端 client_port[1]，永不丢。"""

    def __init__(self, session: Session):
        self.session = session
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data: bytes, addr):
        s = self.session.stats
        s["rtcp_s2c_packets"] += 1
        s["rtcp_s2c_bytes"] += len(data)
        self.transport.sendto(data, (self.session.client_host, self.session.client_ports[1]))


class _RtcpFromClient(asyncio.DatagramProtocol):
    """B.rtcp：收客户端 RTCP（RR），原样转发给 MediaMTX 真实 server_port[1]。"""

    def __init__(self, session: Session, upstream_host: str):
        self.session = session
        self.upstream_host = upstream_host
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data: bytes, addr):
        ports = self.session.server_ports
        if not ports:
            return
        self.session.stats["rtcp_c2s_packets"] += 1
        self.session.stats["rtcp_c2s_bytes"] += len(data)
        self.transport.sendto(data, (self.upstream_host, ports[1]))


class _RtpFromClient(asyncio.DatagramProtocol):
    """B.rtp：本项目只做 play，客户端不发 RTP；若收到只计数并透传，绝不静默丢弃。"""

    def __init__(self, session: Session, upstream_host: str):
        self.session = session
        self.upstream_host = upstream_host
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data: bytes, addr):
        ports = self.session.server_ports
        self.session.stats["client_rtp_packets_unexpected"] += 1
        if ports:
            self.transport.sendto(data, (self.upstream_host, ports[0]))


class RtspUdpRelay:
    def __init__(self, listen_port: int, upstream_host: str, upstream_port: int,
                 loss_pct: float, seed: int, stats_path: Path | None = None):
        self.listen_port = listen_port
        self.upstream = (upstream_host, upstream_port)
        # 丢包率只有一种口径：百分比。3 表示 3%，0.5 表示 0.5%，不做「大于 1 当百分数、
        # 小于 1 当小数」的猜测——那种猜测会把 1% 误读成 100%（v0.6 首跑的真实事故）。
        self.loss = max(0.0, min(1.0, loss_pct / 100.0))
        self.seed = seed
        self.rng = random.Random(seed)
        self.stats_path = stats_path
        self.t0 = time.monotonic()
        self.sessions: list[Session] = []
        self.connections = 0
        self.pending: dict[str, Session] = {}      # CSeq -> 等待响应的 session
        self.errors: list[str] = []

    # -------------------------------------------------- 统计落盘

    def to_dict(self) -> dict:
        sess = [s.to_dict() for s in self.sessions]
        tot = {k: sum(s[k] for s in sess) for k in
               ("rtp_recv_packets", "rtp_recv_bytes", "rtp_dropped_packets",
                "rtp_dropped_bytes", "rtp_forwarded_packets", "rtp_forwarded_bytes",
                "rtcp_s2c_packets", "rtcp_c2s_packets")}
        recv = tot["rtp_recv_packets"]
        tot["effective_loss_pct"] = round(tot["rtp_dropped_packets"] / recv * 100, 3) if recv else None
        return {
            "relay_version": "v0.1",
            "listen_port": self.listen_port,
            "upstream": f"{self.upstream[0]}:{self.upstream[1]}",
            "applied": {
                "loss_pct": round(self.loss * 100, 3),
                "loss_scope": "RTP data packets only (RTCP forwarded unconditionally)",
                "loss_model": "uniform independent per RTP packet (no burst, no reorder)",
                "seed": self.seed,
                "loss_supported": True,
            },
            "connections": self.connections,
            "sessions": sess,
            "totals": tot,
            "errors": self.errors,
            "note": ("中继侧计数证明实验条件生效；客户端表现以 frames.csv / decode_errors / window_fps 为准，"
                     "两者不互相替代"),
        }

    def dump(self) -> None:
        if self.stats_path is None:
            return
        try:
            self.stats_path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
                                       encoding="utf-8")
        except OSError:
            pass

    # -------------------------------------------------- 端口分配

    @staticmethod
    def _bind_adjacent() -> tuple[socket.socket, socket.socket]:
        """绑一对相邻 UDP 端口（偶 RTP / 奇 RTCP）；相邻端口被占就换一对重试。"""
        for _ in range(128):
            s1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s1.bind(("127.0.0.1", 0))
            p = s1.getsockname()[1]
            s2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s2.bind(("127.0.0.1", p + 1))
            except OSError:
                s1.close()
                s2.close()
                continue
            return s1, s2
        raise OSError("无法分配相邻 UDP 端口（已重试 128 次）")

    async def _open_session(self, client_addr, client_ports) -> Session:
        """
        一条 SETUP 建两对 UDP 端点（A 侧下行、B 侧上行），返回会话。
        端点职责见 Session 的文档字符串。
        """
        loop = asyncio.get_running_loop()
        sess = Session(len(self.sessions) + 1, client_addr, client_ports)

        a_rtp_sock, a_rtcp_sock = self._bind_adjacent()
        b_rtp_sock, b_rtcp_sock = self._bind_adjacent()

        a_rtp = _RtpFromServer(sess, self.loss, self.rng, self.t0)
        a_rtcp = _RtcpFromServer(sess)
        b_rtcp = _RtcpFromClient(sess, self.upstream[0])
        b_rtp = _RtpFromClient(sess, self.upstream[0])

        a_rtp_ep, _ = await loop.create_datagram_endpoint(lambda: a_rtp, sock=a_rtp_sock)
        a_rtcp_ep, _ = await loop.create_datagram_endpoint(lambda: a_rtcp, sock=a_rtcp_sock)
        b_rtcp_ep, _ = await loop.create_datagram_endpoint(lambda: b_rtcp, sock=b_rtcp_sock)
        b_rtp_ep, _ = await loop.create_datagram_endpoint(lambda: b_rtp, sock=b_rtp_sock)

        sess.transports = [a_rtp_ep, a_rtcp_ep, b_rtcp_ep, b_rtp_ep]
        sess.relay_rtp_port = a_rtp_sock.getsockname()[1]
        sess.relay_rtcp_port = a_rtcp_sock.getsockname()[1]
        sess.relay_server_rtp_port = b_rtp_sock.getsockname()[1]
        sess.relay_server_rtcp_port = b_rtcp_sock.getsockname()[1]
        sess.stats.update({
            "relay_rtp_port": sess.relay_rtp_port,
            "relay_rtcp_port": sess.relay_rtcp_port,
            "relay_server_rtp_port": sess.relay_server_rtp_port,
            "relay_server_rtcp_port": sess.relay_server_rtcp_port,
        })
        self.sessions.append(sess)
        return sess

    # -------------------------------------------------- 信令转发

    async def handle(self, c_reader: asyncio.StreamReader, c_writer: asyncio.StreamWriter):
        self.connections += 1
        try:
            u_reader, u_writer = await asyncio.open_connection(*self.upstream)
        except OSError as e:
            self.errors.append(f"upstream connect failed: {e}")
            c_writer.close()
            return
        peer = c_writer.get_extra_info("peername") or ("127.0.0.1", 0)
        stop = asyncio.Event()
        try:
            await asyncio.gather(
                self._pump_client_to_server(c_reader, u_writer, peer, stop),
                self._pump_server_to_client(u_reader, c_writer, stop),
            )
        finally:
            for w in (c_writer, u_writer):
                try:
                    w.close()
                except Exception:
                    pass
            for s in self.sessions:
                for t in s.transports:
                    if t is not None:
                        try:
                            t.close()
                        except Exception:
                            pass
            self.dump()

    async def _read_message(self, reader: asyncio.StreamReader, buf: bytes):
        """读一条完整 RTSP 报文（按 Content-Length 处理体）。返回 (raw|None, 剩余缓冲)。"""
        while b"\r\n\r\n" not in buf:
            chunk = await reader.read(65536)
            if not chunk:
                return None, buf
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        clen = 0
        for line in head.split(b"\r\n")[1:]:
            if line.lower().startswith(b"content-length:"):
                try:
                    clen = int(line.split(b":", 1)[1].strip())
                except ValueError:
                    clen = 0
                break
        while len(rest) < clen:
            chunk = await reader.read(65536)
            if not chunk:
                break
            rest += chunk
        body, rest = rest[:clen], rest[clen:]
        return head + b"\r\n\r\n" + body, rest

    async def _pump_client_to_server(self, reader, writer, peer, stop: asyncio.Event):
        buf = b""
        try:
            while True:
                raw, buf = await self._read_message(reader, buf)
                if raw is None:
                    break
                head, body = split_message(raw)
                if is_request(head) and method_of(head) == "SETUP":
                    client_ports = parse_client_ports(head)
                    if client_ports is not None:
                        sess = await self._open_session(peer, client_ports)
                        new_head, _ = rewrite_client_port_request(head, sess.relay_rtp_port)
                        cseq = cseq_of(head)
                        if cseq:
                            self.pending[cseq] = sess
                        raw = join_message(new_head, body)
                writer.write(raw)
                await writer.drain()
        except (ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError):
            pass
        finally:
            stop.set()
            try:
                writer.close()
            except Exception:
                pass

    async def _pump_server_to_client(self, reader, writer, stop: asyncio.Event):
        buf = b""
        try:
            while True:
                raw, buf = await self._read_message(reader, buf)
                if raw is None:
                    break
                head, body = split_message(raw)
                if is_response(head) and header_value(head, "Transport"):
                    cseq = cseq_of(head)
                    sess = self.pending.pop(cseq, None) if cseq else None
                    if sess is not None:
                        new_head, server_ports = rewrite_server_port_response(
                            head, sess.relay_server_rtp_port, sess.client_ports)
                        sess.server_ports = server_ports
                        sess.stats["server_rtp_port"] = server_ports[0] if server_ports else None
                        sess.stats["server_rtcp_port"] = server_ports[1] if server_ports else None
                        raw = join_message(new_head, body)
                writer.write(raw)
                await writer.drain()
        except (ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError):
            pass
        finally:
            stop.set()
            try:
                writer.close()
            except Exception:
                pass

    async def serve(self):
        server = await asyncio.start_server(self.handle, "127.0.0.1", self.listen_port)
        async with server:
            await server.serve_forever()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen", type=int, default=8555)
    ap.add_argument("--upstream-host", default="127.0.0.1")
    ap.add_argument("--upstream", type=int, default=8554)
    ap.add_argument("--loss-pct", type=float, default=0.0,
                    help="RTP 丢包率，可写 3（百分数）或 0.03（小数）")
    ap.add_argument("--seed", type=int, default=20261210,
                    help="丢包随机种子，固定后同条件可复现")
    ap.add_argument("--stats-file", default="")
    args = ap.parse_args()

    stats_path = Path(args.stats_file) if args.stats_file else None
    relay = RtspUdpRelay(args.listen, args.upstream_host, args.upstream,
                         args.loss_pct, args.seed, stats_path)

    async def flusher():
        while True:
            await asyncio.sleep(0.5)
            relay.dump()

    async def runner():
        tasks = [asyncio.create_task(relay.serve())]
        if stats_path:
            tasks.append(asyncio.create_task(flusher()))
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            pass

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        pass
    finally:
        relay.dump()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
