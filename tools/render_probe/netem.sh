#!/bin/sh
# netem 链路整形：给容器内的回环/eth0 加固定带宽、固定时延、固定丢包。
#
# 用法：
#   ./netem.sh apply  --rate 100kbit --delay 20ms --loss 0
#   ./netem.sh show
#   ./netem.sh clear
#
# 与 server.py --kbps 的关系（重要）：
#   - server.py --kbps 是**应用层**限速：按已发送字节校正 sleep，精确到流字节，
#     但不受内核队列影响，不会产生排队时延与突发。
#   - tc netem 是**链路层**整形：有 token bucket 与队列，会产生排队时延，
#     更接近受限链路的真实行为，但带宽精度受内核 HZ 与 burst 影响。
#   同一组实验只用其中一种，并在结果里标注用的是哪种（runner 的 --netem 字段）。
#
# v0.7 批次（batch09_ttff）只用了应用层限速，因此 netem 参数在本版是**预留能力**，
# 未参与任何已发布结论。

IFACE="${NETEM_IFACE:-eth0}"

case "$1" in
  apply)
    shift
    RATE=""; DELAY=""; LOSS=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --rate)  RATE="$2"; shift 2 ;;
        --delay) DELAY="$2"; shift 2 ;;
        --loss)  LOSS="$2"; shift 2 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
      esac
    done
    tc qdisc del dev "$IFACE" root 2>/dev/null
    tc qdisc add dev "$IFACE" root handle 1: tbf \
      rate "${RATE:-100kbit}" burst 32kbit latency 400ms
    if [ -n "$DELAY" ] || [ -n "$LOSS" ]; then
      tc qdisc add dev "$IFACE" parent 1:1 handle 10: netem \
        ${DELAY:+delay "$DELAY"} ${LOSS:+loss "$LOSS"}
    fi
    tc qdisc show dev "$IFACE"
    ;;
  show)
    tc qdisc show dev "$IFACE"
    ;;
  clear)
    tc qdisc del dev "$IFACE" root 2>/dev/null || true
    tc qdisc show dev "$IFACE"
    ;;
  *)
    echo "usage: $0 {apply --rate R --delay D --loss L|show|clear}" >&2
    exit 2
    ;;
esac
