# batch11_netem：链路层整形（内核 netem）下的 TTFF 台阶复现

v0.8 的 32 KiB 起播台阶是在**服务端应用层限速**（`server.py --kbps`）下测到的，
因此无法排除「台阶是限速实现方式的产物」。本批把限速搬到**内核 netem**、
服务端完全不限速（`--kbps 0`），检验台阶是否仍然成立。

结论一句话：**台阶结构与 n 归属完全不变，B 偏高 4.6% ~ 9.4%，TTFF 绝对值高 5% ~ 14%**。
详见 `docs/FINDINGS_v0.9.md` 与 `reports/batch11_netem_link.md`。

## 1. 环境

| 项 | 值 |
|---|---|
| 系统 | Ubuntu 22.04.5 LTS，内核 5.15.0-208-generic |
| 规格 | 4 核 / 4 GB，VMware NAT |
| 管理网卡 | `ens32` 192.168.80.139（SSH，全程不受整形影响） |
| 仓库 | `/home/ubuntu/StreamQoELab`（提交 `39ee102`，Windows 主仓同步） |
| 浏览器 | Chrome 159.0.8154.58（无头，SwiftShader 软解软合成） |
| Python | 3.10.12，PyAV 17.1.0，pytest 9.2.0 |

## 2. 链路与整形

```
Chrome（netns qoe, veth-ns 10.9.0.2） ──veth──> server（宿主, veth-host 10.9.0.1）
                                       netem 挂在 veth-host 的 egress（= 下行方向）
```

首次使用先给执行位（脚本从 Windows 侧写入，Linux 上不带 +x）：`chmod +x tools/render_probe/netem_lab.sh`。

```bash
sudo tools/render_probe/netem_lab.sh up
sudo tools/render_probe/netem_lab.sh apply --rate 100kbit --delay "20ms 10ms"
sudo tools/render_probe/netem_lab.sh show     # 看配置 + 计数器
sudo tools/render_probe/netem_lab.sh down     # 收尾：拆 netns 与 veth
```

链路生效的判据不是「命令没报错」，而是 qdisc 计数器有包量：

```
qdisc netem 8002: root refcnt 5 limit 1000 delay 50ms 10ms 25% loss 2%
 Sent 47008 bytes 77 pkt (dropped 0, overlimits 0 requeues 0)
```

## 3. 复现命令

服务端（宿主，绑 veth 侧、不应用层限速）：

```bash
python tools/render_probe/server.py \
  --root <素材目录> --port 18100 --host 10.9.0.1 --kbps 0
```

runner（Chrome 进 netns）：

```bash
python tools/render_probe/runner.py \
  --root <素材目录> --out <输出目录> \
  --media h264_200k_10132105415.mp4 h264_600k_5010279097.mp4 \
          h264_1500k_5010279097.mp4 h264_3000k_5010279097.mp4 h264_3000k_9480678073.mp4 \
  --kbps 0 --reps 2 --tag b11_step \
  --port-start 18200 \
  --host 10.9.0.1 \
  --chrome-wrap 'ip netns exec qoe' \
  --ffprobe /usr/bin/ffprobe
```

主实验的「带宽档」由 `netem_lab.sh apply --rate` 提供（100 kbit / 150 kbit 两轮各跑一遍），
`runner --kbps` 固定为 `0`，避免两层限速叠加。

单因素档（`delay` / `loss`）复用 v0.8 的应用层 100 kbps 档作基线，只在其上加 netem，
用于观察劣化项的方向与量级，不参与台阶反解。

## 4. 数据文件

| 文件 | 行数 | 含义 |
|---|---|---|
| `samples.csv` | 17 | 单因素 `delay` / `loss` **逐次**样本（含 5% 丢包的重尾单点） |
| `main_rate.csv` | 10 | 主实验：素材 × 带宽档，值为同档 2 次重复的**均值** |

> **数据来源须如实标注**：本目录两份 CSV 由 `reports/batch11_netem_link.md` 的结果表**重建**，
> 用于把结论与表格纳入版本管理；Linux 侧 runner 的原始逐样本 CSV **未回传入库**。
> 因此 `main_rate.csv` 的 `reps` 列是重复次数、`ttff_render_ms` 是均值，
> 不能当逐次样本做方差分析；需要分布时须重跑并把 raw CSV 拷回本目录 `raw/`。

字段：

| 列 | 含义 |
|---|---|
| `group` / `phase` | `delay` / `loss`；档位标识 |
| `netem` | 生效的 tc 参数（`none` 表示无 qdisc） |
| `media` | 素材文件名（不含 `.mp4`） |
| `rep` | 第几次重复 |
| `ttff_render_ms` | 首帧 rVFC 回调 − 播放请求（毫秒） |
| `quality_flag` | `ok` / `ok_heavy_tail` / `ok_partial` |
| `note` | qdisc 丢包计数、异常说明 |

## 5. 与本仓库其它批次的对应

| 对照项 | 批次 | 数值来源 |
|---|---|---|
| 应用层限速基线 | `batch10_extend` | `experiments/batch10_extend/samples.csv`（332 条 ok） |
| 链路层整形 | `batch11_netem`（本批） | `main_rate.csv`、`samples.csv` |
| 反解公式 | 两批一致 | 只用最靠近的两档低带宽，见 `docs/FINDINGS_v0.8.md` |

## 6. 已知问题

- `h264_3000k_5010279097` 在 `150kbit` 下 rep1 出现 `page_timeout`（120s 超时），
  已排除出统计；该素材在 150 kbit 需读满 4 块（约 128 KiB），qdisc 排队叠加后触及超时阈值。
  属实验参数设置问题，不影响台阶归属（该素材 n=4 由 100 kbit 档与 rep2 共同确认）。
- 单因素档仅 2 ~ 3 次重复，只支撑方向性结论。
- 整形只作用于下行（`veth-host` egress），上行请求未整形。
- `--ffprobe` 在 Linux 侧需显式传 `/usr/bin/ffprobe`，尚未跨平台自动探测。

## 7. 收尾清单（跑完必须做）

```bash
pkill -f render_probe/server.py
sudo tools/render_probe/netem_lab.sh down
ip netns list          # 期望为空
ip link | grep veth    # 期望无 veth-host / veth-ns
ls /tmp | grep -c chrome   # 期望 0
df -h /                # 记录剩余空间
```

本批实测收尾结果：进程 0、Chrome profile 0、netns 0、磁盘 9.1 G / 25%。
