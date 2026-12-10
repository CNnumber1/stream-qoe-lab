#!/bin/sh
# netem_lab.sh — 单机 netns + veth 虚拟链路上的内核 netem 链路整形（v0.9 / batch11_netem）
#
# 与 netem.sh 的区别（重要，别混用）：
#   - netem.sh      ：给**容器内** eth0 加整形，要求服务端和 Chrome 在同一个 netns 里，
#                     netem 只能挂在容器网卡上，宿主侧不可见。
#   - netem_lab.sh  ：在宿主上建一个独立 netns（qoe），Chrome 用
#                     `ip netns exec qoe` 跑进去，服务端留在宿主；
#                     netem 挂在 **宿主侧 veth egress**（= 下行方向），
#                     宿主的管理网卡（如 ens32）与 SSH 完全不受影响。
#
# 链路拓扑：
#
#   Chrome（netns qoe, veth-ns 10.9.0.2） ──veth──> server（宿主, veth-host 10.9.0.1）
#                                          netem 挂在 veth-host 的 egress
#
# 用法（需 root）：
#   sudo ./netem_lab.sh up                                  # 建 netns + veth + 路由
#   sudo ./netem_lab.sh apply --rate 100kbit --delay "20ms 10ms"
#   sudo ./netem_lab.sh apply --loss "5%"
#   sudo ./netem_lab.sh show                                # 看配置与计数器
#   sudo ./netem_lab.sh clear                               # 只清 qdisc，保留链路
#   sudo ./netem_lab.sh down                                # 拆 netns + veth
#
# 配套的 runner 调用（server 绑 veth 侧，Chrome 进 netns）：
#   python tools/render_probe/server.py --root <素材> --host 10.9.0.1 --port 18100 --kbps 0
#   python tools/render_probe/runner.py --host 10.9.0.1 --chrome-wrap 'ip netns exec qoe' ...
#
# 注意：netem 只作用于 veth-host 的 egress，即「服务端 → Chrome」的下行方向；
# 上行（请求）不整形。要双向整形需在 netns 侧再挂一条 netem。
set -eu

NS="${NETEM_NS:-qoe}"
VH="${NETEM_VH:-veth-host}"
VN="${NETEM_VN:-veth-ns}"
HOST_CIDR="${NETEM_HOST_CIDR:-10.9.0.1/24}"
NS_CIDR="${NETEM_NS_CIDR:-10.9.0.2/24}"
HANDLE="${NETEM_HANDLE:-8002:}"
LIMIT="${NETEM_LIMIT:-200000}"

need_root() {
  [ "$(id -u)" = "0" ] || { echo "需要 root（tc / ip netns）" >&2; exit 1; }
}

cmd_up() {
  need_root
  ip netns add "$NS" 2>/dev/null || true
  ip link del "$VH" 2>/dev/null || true
  ip link add "$VH" type veth peer name "$VN"
  ip link set "$VN" netns "$NS"
  ip addr add "$HOST_CIDR" dev "$VH"
  ip link set "$VH" up
  ip netns exec "$NS" ip addr add "$NS_CIDR" dev "$VN"
  ip netns exec "$NS" ip link set "$VN" up
  ip netns exec "$NS" ip link set lo up
  ip netns exec "$NS" ip route add default via "${HOST_CIDR%%/*}" 2>/dev/null || true
  echo "link up: host ${HOST_CIDR%%/*} ($VH) <-> netns $NS (${NS_CIDR%%/*})"
}

cmd_apply() {
  need_root
  RATE=""; DELAY=""; LOSS=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --rate)  RATE="$2"; shift 2 ;;
      --delay) DELAY="$2"; shift 2 ;;
      --loss)  LOSS="$2"; shift 2 ;;
      *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
  done
  [ -n "$RATE$DELAY$LOSS" ] || { echo "至少给一个 --rate / --delay / --loss" >&2; exit 2; }

  tc qdisc del dev "$VH" root 2>/dev/null || true
  # netem 自带 rate（token bucket），与 `tbf + netem` 相比少一层队列、
  # 带宽精度受内核 HZ 与 burst 影响，但对「台阶是否成立」这一量级的问题足够。
  tc qdisc add dev "$VH" root handle "$HANDLE" netem \
    ${RATE:+rate "$RATE" limit "$LIMIT"} \
    ${DELAY:+delay $DELAY} \
    ${LOSS:+loss "$LOSS"}
  tc qdisc show dev "$VH"
}

cmd_show() {
  need_root
  tc -s qdisc show dev "$VH"
}

cmd_clear() {
  need_root
  tc qdisc del dev "$VH" root 2>/dev/null || true
  tc qdisc show dev "$VH"
}

cmd_down() {
  need_root
  tc qdisc del dev "$VH" root 2>/dev/null || true
  ip netns del "$NS" 2>/dev/null || true
  ip link del "$VH" 2>/dev/null || true
  echo "link down: netns $NS 与 $VH 已删除"
  # 幂等收尾：确保没有残留 process / netns
  echo "残留 netns: $(ip netns list | wc -l)  残留 veth-host: $(ip link show "$VH" 2>/dev/null | wc -l)"
}

case "${1:-}" in
  up)    shift; cmd_up ;;
  apply) shift; cmd_apply "$@" ;;
  show)  cmd_show ;;
  clear) cmd_clear ;;
  down)  cmd_down ;;
  *)
    echo "usage: $0 {up|apply --rate R --delay \"D J\" --loss L|show|clear|down}" >&2
    exit 2
    ;;
esac
