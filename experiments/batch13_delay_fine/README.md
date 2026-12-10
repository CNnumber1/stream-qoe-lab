# batch13_delay_fine —— delay 曲线加密 + 复合档重复提到每素材 12 次

- 结论版本：`docs/FINDINGS_v0.11.md`
- 报告：`reports/batch13_delay_fine.md`
- 运行日期：2026-12-10 19:05–19:31（VM 本地时间，UTC+8）
- 目的：给 `delay` 单因素补 30 / 40 / 60 / 80 ms 四档（v0.10 在 20~50 ms 之间没有数据点），
  并把复合档（rate + 40 ms + 1% loss）每素材重复从 2 次提到 10 次（并入 b12 后共 12 次）

---

## 1. 环境与链路

| 项 | 值 |
|---|---|
| 系统 | Ubuntu 22.04.5 LTS，内核 5.15.0-208-generic，4 vCPU / 约 3.9 GB / 40 GB |
| 仓库 | `/home/ubuntu/StreamQoELab` |
| 浏览器 | Chrome 159.0.8154.58（无头，`--no-sandbox`、SwiftShader） |
| ffprobe | `/usr/bin/ffprobe`（Linux 需显式传 `--ffprobe`） |
| 链路 | Chrome 在 netns `qoe`（10.9.0.2）→ veth → 服务端在宿主（10.9.0.1）；netem 挂 `veth-host` **egress**（只整形下行） |
| 链路脚本 | `tools/render_probe/netem_lab.sh`（`up` / `apply` / `show` / `clear` / `down`） |
| 批跑脚本 | `/home/ubuntu/StreamQoELab/temp/b13_run.sh`（root + `setsid nohup`，结束后 `down` 并 chown 回 ubuntu） |

runner 关键参数：

```
--host 10.9.0.1 --chrome-wrap 'ip netns exec qoe' --ffprobe /usr/bin/ffprobe
--root <素材目录> --out <输出目录> --kbps <应用层限速> --reps <次数> --tag <stage>
```

---

## 2. 跑了什么

后台一次性执行 6 个 stage，中间不人工干预：

| stage | 类型 | 素材 | 应用层 `--kbps` | netem | reps | 时间 | 结果 |
|---|---|---|---|---:|---|---:|---|---|
| `s_delay_30` | 单因素 | `h264_200k_8688311915.mp4` | 100 | `--delay "30ms 10ms"` | 10 | 19:05:21–19:06:03 | rc=0，rows=11 |
| `s_delay_40` | 单因素 | 同上 | 100 | `--delay "40ms 10ms"` | 10 | 19:06:03–19:06:45 | rc=0，rows=11 |
| `s_delay_60` | 单因素 | 同上 | 100 | `--delay "60ms 10ms"` | 10 | 19:06:45–19:07:28 | rc=0，rows=11 |
| `s_delay_80` | 单因素 | 同上 | 100 | `--delay "80ms 10ms"` | 10 | 19:07:28–19:08:10 | rc=0，rows=11 |
| `c100_d40_l1` | 复合档 | 5 素材 | 0（netem `rate 100kbit`） | `--rate 100kbit --delay "40ms 10ms" --loss "1%"` | 10 | 19:08:10–19:22:08 | rc=0，rows=51（4 次 page_timeout） |
| `c150_d40_l1` | 复合档 | 5 素材 | 0（netem `rate 150kbit`） | `--rate 150kbit --delay "40ms 10ms" --loss "1%"` | 10 | 19:22:08–19:31:25 | rc=0，rows=51（0 次失败） |

合计 140 次运行：**136 ok，4 page_timeout**，全部落在 `c100_d40_l1` 的 `h264_3000k_9480678073.mp4`（rep 2 / 5 / 6 / 10）。

收尾：`=== b13 all done ===`，`netem_lab.sh down` 已执行，残留 netns / veth 为 0。

---

## 3. 整形生效证据（qdisc 计数器）

`tc -s qdisc show dev veth-host` 摘录（每 stage 前后的完整输出见 `raw/<stage>_counters_*.txt`）：

| stage | qdisc 参数 | Sent pkt | dropped |
|---|---|---:|---:|
| `s_delay_30` | `delay 30ms 10ms` | 813 | 0 |
| `s_delay_80` | `delay 80ms 10ms` | 580 | 0 |
| `c100_d40_l1` | `rate 100Kbit delay 40ms 10ms loss 1%` | 8195 | 56（0.68%） |
| `c150_d40_l1` | `rate 150Kbit delay 40ms 10ms loss 1%` | 7906 | 45（0.57%） |

丢包实测低于设定的 1%，与 v0.9 / v0.10 同现象（netem 的 loss 作用在 rate 整形之后的包上）。

---

## 4. 目录与文件

```
experiments/batch13_delay_fine/
├── README.md                  本文件
├── fit.py                     派生量：delay 斜率拟合 + 复合档 B 反解 → summary_fit.csv
├── summary_single.csv         单因素合并统计（本批 + batch12 的 0/20/50/100 ms 档）
├── summary_compound.csv       复合档逐素材统计（本批 10 次 + batch12 2 次 = 12 次）
├── summary_fit.csv            拟合结果与 B 反解
└── raw/
    ├── <stage>.csv            runner 原始逐样本 CSV（6 份）
    ├── <stage>_counters_before.txt / _after.txt
    ├── _raw_json.tgz          136 份 raw_*.json 归档（page_timeout 的 4 次无 json）
    └── json/<stage>/raw_<port>.json
```

### runner CSV 字段（与本仓 v0.9 起一致）

| 字段 | 含义 |
|---|---|
| `media` | 素材文件名 |
| `rep` | 该素材第几次重复（1-based） |
| `ok` | `True` / `False` |
| `error` | 失败原因，如 `page_timeout` / `server_port_timeout` |
| `ttff_render_ms` | 首帧**渲染呈现**时间（本仓主指标） |
| `ttff_compositor_ms` | 首帧合成器时间 |
| `decode_ready_ms` / `playing_ms` | 解码就绪 / playing 事件时间 |

### 统计口径（`experiments/batch12_repeat/analyze.py`）

```
.venv\Scripts\python.exe experiments\batch12_repeat\analyze.py ^
  --raw <batch12_repeat>\raw --raw <batch13_delay_fine>\raw ^
  --out <batch13_delay_fine>
```

- 仅统计 `ok=True` 且 `ttff_render_ms` 非空的行；失败/超时只计入 `n_fail`，不进任何分位；
- 同一档位跨 raw 目录按 `batches` 合并（本批 `delay 20ms` 的 n = 10 + 30 = 40 沿用 batch12）；
- `delta_*` 以合并后的 `delay 0ms` 为基线；
- 重尾阈值 `HEAVY_TAIL_MS = 3000`，只计数、不剔除。

派生量：

```
.venv\Scripts\python.exe experiments\batch13_delay_fine\fit.py
```

- `delay_fit_all`：0~100 ms 全部 8 点 OLS；
- `delay_fit_ge30`：≥30 ms 段 OLS（对外引用的斜率取这一条）；
- `compound_B`：逐素材 `B = (mean_100kbit − mean_150kbit) / (1/12500 − 1/18750)`，并给 `n_steps_ref`（仅参考，不当作台阶归属）。

---

## 5. 结果摘要（详见 FINDINGS_v0.11）

| 项 | 结果 |
|---|---|
| delay 曲线 | 0/20/30/40/50/60/80/100 ms 八点单调上升；20 ms 档在噪声内，拐点在 20~30 ms 之间 |
| delay 斜率 | ≥30 ms 段 **1.815 ms TTFF / ms 单向下行延迟**，R² = 0.980；全部 8 点 1.496，R² = 0.934 |
| 复合档 B | 44.1 / 54.0 / 97.8 / 156.3 / 215.4 KiB（末尾为下界），随素材码率单调上升 |
| 复合档离散 | n=2 时 34.9~134.5 KiB，n=12 时 44.1~215.4 KiB：离散来自素材差异而非重复不足 |
| 右删失 | `c100_d40_l1` 的 `h264_3000k_9480678073` 4/10 次 `page_timeout`（TTFF > 30 s） |

---

## 6. 已知问题

1. `page_timeout` 的 4 次没有 raw JSON，也没有真实 TTFF 值，只能当右删失；本批未用更大 `--timeout` 去把它们测出来。
2. 复合档只跑了 100 / 150 kbit 两档，B 反解的公式结构要求两档，没有第三档做交叉验证。
3. 未抓包，"斜率 ≈ 1.8 个串行下行往返"是等效解释。
4. 单因素仍是单素材，曲线形状是否随素材变化未知。
5. `s_delay_30` 与 `s_delay_80` 的 Sent pkt（813 / 580）不同，来源是每 stage 重建 qdisc 后计数清零 + 该档重传量不同，不影响分位统计，仅作"整形确实作用过该流量"的证据。

## 7. 收尾清单

- [x] 6 个 stage 全部 rc=0，进度日志 `progress.log` 完整
- [x] qdisc counters 逐 stage 入库
- [x] 原始 CSV ×6、raw JSON ×136 回传入库
- [x] `summary_single.csv` / `summary_compound.csv` / `summary_fit.csv` 生成
- [x] 结论写入 `docs/FINDINGS_v0.11.md`，报告 `reports/batch13_delay_fine.md`
- [x] `netem_lab.sh down` 执行，VM 侧 netns / veth 清理干净
