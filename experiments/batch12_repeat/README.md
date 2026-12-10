# batch12_repeat：单因素劣化的重复性复核（n=30~40）

v0.9 的 `delay` / `loss` 单因素档每档只有 2~3 次重复，只够方向性判断。本批把每档提到 30~40 次，
补齐分位统计（P50 / P90 / P95），并反查 v0.9 里"5% 丢包才有重尾"这一读法是否成立。

同时把 v0.9 主实验（5 素材 × 2 带宽档）与复合档的 runner **原始逐样本 CSV** 全部回传入库 ——
`batch11_netem` 目录里的两份 CSV 是由报告表格**重建**的，不能做方差分析，本批的 `raw/` 才是逐次证据。

一句话结论：**delay 20 ms 在噪声内（n=40，Δ+0.8 ms）；loss 只抬尾部不动中位数，重尾 8/120 与丢包率无显著单调关系（Fisher p ≥ 0.21）**。
详见 `docs/FINDINGS_v0.10.md` 与 `reports/batch12_repeat.md`。

## 1. 环境

| 项 | 值 |
|---|---|
| 系统 | Ubuntu 22.04.5 LTS，内核 5.15.0-208-generic |
| 规格 | 4 核 / 4 GB，VMware NAT |
| 管理网卡 | `ens32` 192.168.80.139（SSH，全程不受整形影响） |
| 仓库 | `/home/ubuntu/StreamQoELab`（提交 `56a631b` 起的 netem_lab.sh） |
| 浏览器 | Chrome 159.0.8154.58（无头，SwiftShader） |
| Python | 3.10.12，PyAV 17.1.0 |

## 2. 链路

```
Chrome（netns qoe 10.9.0.2） ──veth──> server（宿主 veth-host 10.9.0.1）
                              netem 挂 veth-host egress（下行）
```

```bash
sudo tools/render_probe/netem_lab.sh up
sudo tools/render_probe/netem_lab.sh apply --loss "3%"
sudo tools/render_probe/netem_lab.sh show     # 看配置 + dropped 计数
sudo tools/render_probe/netem_lab.sh down
```

## 3. 两批执行

| 批次 | 档位 | 重复 | 目录 |
|---|---|---:|---|
| `b11`（v0.9 主实验 + 单因素 10 次批） | 7 个单因素档 + 2 个复合档 | 10 / 10（复合 2） | `/home/ubuntu/StreamQoELab/temp/probe_out/b11/<tag>/` |
| `b11b`（本批新增 30 次批） | `r30_loss_1` / `r30_loss_3` / `r30_loss_5` / `r30_delay_20` | 30 | `/home/ubuntu/StreamQoELab/temp/probe_out/b11b/<tag>/` |

单因素固定素材 `h264_200k_8688311915.mp4`、服务端 `--kbps 100`、只加 netem 单项：

```bash
python tools/render_probe/runner.py \
  --root <素材目录> --out <输出目录> \
  --media h264_200k_8688311915.mp4 --kbps 100 --reps 30 --tag r30_loss_3 \
  --host 10.9.0.1 --port-start 18500 \
  --chrome-wrap 'ip netns exec qoe' --ffprobe /usr/bin/ffprobe --netem r30_loss_3
```

每个 30 次档在 runner 前后各抓一次 `tc -s qdisc show dev veth-host`，存为 `counters_before.txt` / `counters_after.txt`，
用来证明劣化真的生效（delay 档 dropped 必须为 0，否则延迟结论被隐藏丢包污染）。

## 4. 数据文件

| 文件 | 行数 | 含义 |
|---|---:|---|
| `raw/s_delay_0.csv` … `raw/s_loss_5.csv` | 各 10 | 单因素 10 次批（逐次） |
| `raw/r30_loss_1.csv` / `r30_loss_3.csv` / `r30_loss_5.csv` / `r30_delay_20.csv` | 各 30 | 本批 30 次重复 |
| `raw/c100_d40_l1.csv` / `c150_d40_l1.csv` | 各 10 | 复合档（5 素材 × 2 次） |
| `raw/<stage>_counters_before.txt` / `_counters_after.txt` | — | 每档起止的 qdisc 计数 |
| `raw/json/<stage>/raw_<port>.json` | 210 份 | 逐次原始记录（runner 原样输出） |
| `raw/_raw_json.tgz` / `raw/_raw_json_r30.tgz` | — | 上述 JSON 的回传压缩包原样保留 |
| `summary_single.csv` | 8 | `analyze.py` 生成：逐档 n / mean / std / P50 / P90 / P95 / max / Δ / 重尾次数 |
| `summary_compound.csv` | 10 | `analyze.py` 生成：复合档逐素材离散度 |
| `analyze.py` | — | 统计脚本 |

字段（raw CSV，runner 原样）：

| 列 | 含义 |
|---|---|
| `media` | 素材文件名（不含 `.mp4`） |
| `rep` | 第几次重复 |
| `ok` / `error` | 该次是否成功、失败原因 |
| `ttff_render_ms` | 首帧 rVFC 回调 − 播放请求（毫秒），**本批主指标** |
| `ttff_compositor_ms` / `decode_ready_ms` / `playing_ms` | 中间时间点，用于口径对照 |
| `nav_to_click_ms` | 导航到起播点击，用于识别环境抖动 |
| `first_kf_bytes` / `media_bytes` | 首关键帧字节、素材总字节 |
| `kbps_limit` | 服务端应用层限速（单因素档固定 100，主实验档 0） |
| `netem` | 该档 netem 标识 |

统计口径（`analyze.py`）：

- 只统计 `ok=True` 且 `ttff_render_ms` 非空的行，失败行单列 `n_fail`，不参与分位。
- 同一档位跨批次（10 次批 + 30 次批）合并统计，`batches` 列记录来源。
- 分位用线性插值；重尾阈值 3000 ms 只用于**计数**，不用于剔除样本。

## 5. 结果摘要

单因素（毫秒，基线 `delay 0ms` mean 2656.0）：

| 档位 | n | mean | std | P50 | P95 | Δmean | 重尾 |
|---|---:|---:|---:|---:|---:|---:|---:|
| delay 20ms | 40 | 2656.8 | 25.5 | 2649.7 | 2713.0 | +0.8 | 0 |
| delay 50ms | 10 | 2700.6 | 15.8 | 2700.1 | 2725.3 | +44.6 | 0 |
| delay 100ms | 10 | 2787.9 | 35.3 | 2770.3 | 2850.2 | +132.0 | 0 |
| loss 1% | 40 | 2676.0 | 139.0 | 2637.4 | 2723.5 | +20.0 | 2 |
| loss 2% | 10 | 2657.0 | 26.7 | 2657.7 | 2693.2 | +1.1 | 0 |
| loss 3% | 30 | 2730.7 | 217.3 | 2650.1 | 3286.8 | +74.8 | 4 |
| loss 5% | 40 | 2687.8 | 135.1 | 2651.1 | 2794.7 | +31.9 | 2 |

完整表与结论见 `docs/FINDINGS_v0.10.md` 第 3、4 节。

## 6. 已知问题

- **复合档只有 2 次重复**，逐素材 spread 0.9~3473 ms，不能反解 B（做了会得到 61~240 MiB 的荒谬值）。
  本批只把复合档当"离散度证据"记录，判读需求见 `docs/FINDINGS_v0.10.md` 第 8 节优先级 1。
- 单因素只用一个 200k 素材，内容/码率对劣化敏感度的影响未覆盖。
- 只整形下行，上行请求 RTT 未整形，请求侧的延迟贡献被低估。
- `loss 3%` 的 4 次重尾集中在同一档，P90 被抬到 3257.6；n = 30 尚不足以估计更细的尾部概率。
- 30 次批在两小时内连续执行，VM 温度/负载漂移未单独记录（`nav_to_click_ms` 可作粗查指标）。

## 7. 收尾清单（跑完必须做）

```bash
pkill -f render_probe/server.py
sudo tools/render_probe/netem_lab.sh down
ip netns list            # 期望为空
ip link | grep veth      # 期望无 veth-host / veth-ns
ls /tmp | grep -c chrome # 期望 0
```

本批实测收尾：`=== b11b all done ===`，netns 0、veth-host 0、Chrome profile 0，两批共 210 次运行 0 失败。
