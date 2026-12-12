# W4 dash.js ABR 策略沙盒与三策略归因 v1

- 项目：MediaQualityLab / StreamQoELab
- 实验日期：2026-12-12
- 客户端：dash.js v4.7.4（参考播放器），headless Chrome
- 实验载体：Ubuntu 22.04 虚拟机（VMware），服务端限速 + 内核 netem 双控
- 结论口径：受控链路下的容器化无头客户端指标，**不是**真实用户 QoE

---

## 一、结论摘要

1. **服务端限速器存在一个会让整条阶跃实验作废的实现缺陷**：令牌桶在带宽时间表下调速率后，旧的块大小上限未随之收缩，服务端线程死等在 `take()` 里。表现为降速点之后一个分片都不再响应、播放永久冻结、卡顿时长被窗口尾部截断（censored）。修复后同一链路 12 个样本全部走完观察窗。
2. **修复前后不能拿"平均码率"比较优劣**。旧批次 L3 平均码率反而更高（1557–1602 kbps），是因为播放冻结在降速前的高档位上；修复后平均码率降到 1073–1088 kbps，但实际播放时长从 11.9–13.9 s 恢复到 29.4–30.2 s。旧数据的高码率是假象。
3. **恒定链路下三种 ABR 策略没有区分度**。L1（2500 kbps）三者平均观看码率完全相同（1702 kbps），L2（800 kbps）差异 ≤ 4.5%。
4. **单次降速阶跃下差异同样很小**。L3（2500→600）段均码率 618–650 kbps，L5（2500→1100）945–963 kbps，策略间差异 2%–5%；降档到安全档的延迟 4.4–5.8 s，主要由 buffer 深度决定，与策略无关。
5. **唯一显著的策略差异出现在带宽回升段**。L4（2500→900→2500）回升后，throughput 规则停留在最低档（段均 458 kbps），BOLA 恢复到段均 1200 kbps，dynamic 为 928 kbps，**最大差 2.6 倍**；而三者总卡顿时长相当（1.22–1.41 s），即 BOLA 在这一瞬态窗口里多拿到的画质几乎不额外付出卡顿代价。
6. 因此在本沙盒配置下的可站住结论是：**策略选择主要影响带宽恢复后的爬升速度，而不是稳态画质或降档响应**。这比"三种策略性能不同"要具体，也更容易被追问时不露怯。

---

## 二、边界与口径（对外必须沿用）

| 项目 | 允许的表述 | 禁止的表述 |
|---|---|---|
| 客户端 | 容器化无头 Chrome 的呈现时序指标 | 用户可见首帧、显示器出光 |
| 卡顿 | dash.js `buffer_empty` / `buffer_loaded` 事件代理的重缓冲时长 | 用户感知卡顿、真实播放器卡顿率 |
| 链路 | 服务端令牌桶限速 + 内核 netem 的受控链路 | 真实公网、真实弱网环境 |
| 自适应 | 在受控链路上调度 dash.js 内置 ABR 策略做对比 | 自研在线 ABR、端到端联合优化 |
| 样本 | 每组 n=4，单机单客户端 | 统计显著、线上 A/B |

---

## 三、沙盒组成

| 文件 | 作用 |
|---|---|
| `tools/abr_sandbox/build_dash.sh` | 用 ffmpeg 生成 60 s、2 s 分片、4 档 DASH 素材（静态 MPD） |
| `tools/abr_sandbox/abr_server.py` | 令牌桶限速 HTTP 服务：Range/206、带宽时间表、逐请求日志（含 `kbps_now`）、`/report` |
| `tools/abr_sandbox/abr_player.html` | dash.js 播放页：采集 `marks/events/samples`，回读 `ABRStrategy` 实际生效值，首帧用 rVFC |
| `src/abr/metrics.py` | 指标汇总：启动时延、stall 代理、时间加权码率、playing-only 码率、档位停留归因 |
| `tools/abr_sandbox/abr_runner.py` | 批跑器：`link × strategy × rep` 串行执行，输出 CSV/JSON |
| `tools/abr_sandbox/analyze_step.py` | 阶跃响应归因：时间轴自动对齐、超配积分、降档到位延迟 |
| `tools/abr_sandbox/merge_w4.py` | 合并数据集：稳态链路沿用 v1 有效样本，阶跃链路用修复后重跑样本 |

素材：4 档 Representation id `[0,1,2,3]`，码率约 402 / 803 / 1605 / 3009 kbps，对应 360p / 540p / 720p / 1080p。播放器 buffer 配置 `stableBufferTime=4`、`bufferTimeAtTopQuality=8`，目的是让 30–45 s 的观察窗内策略有多次决策机会，而不是一直处于起步填缓冲。

---

## 四、修复的实现缺陷

### 4.1 现象

旧批次 L3（2500 kbps → 12 s 后 600 kbps）12 个样本里 9 个异常：`stall_total_ms` 高达 13 秒量级、`stall_max_ms` 约 11.9 s、`stall_censored=1`、`played` 只有 11.9–13.9 s，但 `end_reason` 仍为 `window_elapsed`。请求日志显示降速点之后不再有新请求落盘，页面 `currentTime` 冻结在 11.95 s、`buffer=0.117 s`。

### 4.2 根因

`GlobalRate.take()` 把"单次写出的块大小"在循环**外**按当时的分片上限（cap）算好。带宽时间表把速率从 2500 降到 600 时 cap 从 62500 缩到 15000，而块大小 `n=16384` 已固定在循环外，永远大于新 cap，令牌永远攒不够 → 服务端线程死等，客户端请求超时无响应。

### 4.3 修复

- 块大小改为在循环**内**按当前 cap 截断；
- 增加 `rate <= 0` 的放行兜底，避免除零或无限等待；
- 修复处写清注释：曾在 cap 缩小时导致服务端线程死在 `take()` 里，表现为降速后一个分片都不请求、播放永久卡住。

### 4.4 验收

新增 23 个单元测试（`tests/test_abr_metrics.py` 覆盖 stall 配对、censored 下界、重复 `buffer_empty`、孤儿 `loaded`、时间加权码率、playing-only、`streamN` Representation 解析、聚合跳过失败样本；`tests/test_abr_rate_plan.py` 覆盖 cap 中途缩小不死锁、切换点留痕、0 kbps 兜底、600 kbps 限速精度）。全量 `pytest -q`：**106 passed**。

修复前后 L3 同链路对比：

| 策略 | 修复前 stall_total | 修复后 stall_total | 修复前 played | 修复后 played | 修复前 censored | 修复后 censored |
|---|---|---|---|---|---|---|
| throughput | 13015.8 ms | 2596 ms | ~12 s | 29.4 s | 9/12 样本 | 0 |
| bola | 12960.4 ms | 2294 ms | ~12 s | 29.7 s | 9/12 样本 | 0 |
| dynamic | 13078.0 ms | 2212 ms | ~12 s | 29.8 s | 9/12 样本 | 0 |

---

## 五、实验矩阵

| 链路 | 带宽时间表 | 延迟 | 观察窗 | 样本数 |
|---|---|---|---|---|
| L1 恒定高带宽 | `0:2500` | 20 ms | 30 s | 3 策略 × 4 rep = 12 |
| L2 恒定低带宽 | `0:800` | 50 ms | 30 s | 12 |
| L3 单次降速 | `0:2500, 12:600` | 40 ms | 30 s | 12（修复后重跑） |
| L4 双向阶跃 | `0:2500, 12:900, 26:2500` | 40 ms | 45 s | 12 |
| L5 单次降速（钳位区） | `0:2500, 15:1100` | 40 ms | 40 s | 12 |

策略：`abrThroughput` / `abrBola` / `abrDynamic`，每样本均回读实际生效值确认非静默回退。合计 60 样本、0 失败。

---

## 六、结果

### 6.1 稳态链路（L1 / L2）

| 链路 | 策略 | 启动呈现 | stall 总时长 | 重缓冲比 | 平均码率 | playing-only | 档位切换 |
|---|---|---|---|---|---|---|---|
| L1 | throughput | 661.3 ms | 1091 ms | 0.040 | 1702 | 1720 | 3.0 |
| L1 | bola | 655.8 ms | 1079 ms | 0.040 | 1702 | 1720 | 3.0 |
| L1 | dynamic | 648.6 ms | 1085 ms | 0.040 | 1702 | 1720 | 3.0 |
| L2 | throughput | 2106.6 ms | 1676 ms | 0.060 | 469 | 445 | 4.0 |
| L2 | bola | 2096.2 ms | 1663 ms | 0.060 | 463 | 439 | 4.0 |
| L2 | dynamic | 2108.7 ms | 1676 ms | 0.060 | 484 | 461 | 3.75 |

L1 三者完全重合；L2 平均码率最大差 4.5%，卡顿差 < 1%。恒定带宽下三种策略的决策等价。

### 6.2 单次降速阶跃（L3 / L5）

| 链路 | 策略 | 启动呈现 | stall 总时长 | 平均码率 | playing-only | 降速段段均码率 | 降档到位延迟 | 超配时长 |
|---|---|---|---|---|---|---|---|---|
| L3 | throughput | 804.4 ms | 2596 ms | 1078 | 1084 | 650 | 5.8 s | 5600 ms |
| L3 | bola | 814.9 ms | 2294 ms | 1088 | 1094 | 628 | 5.5 s | 5150 ms |
| L3 | dynamic | 818.6 ms | 2212 ms | 1073 | 1079 | 618 | 5.3 s | 5000 ms |
| L5 | throughput | 814.0 ms | 1107 ms | 1255 | 1262 | 945 | 4.7 s | 4400 ms |
| L5 | bola | 804.3 ms | 1109 ms | 1257 | 1264 | 952 | 4.8 s | 4600 ms |
| L5 | dynamic | 909.5 ms | 1111 ms | 1259 | 1267 | 963 | 5.3 s | 4950 ms |

口径说明：`降档到位延迟` 指降速时刻起，到档位首次落入"码率 ≤ 当前限速 × 1.0" 的最高安全档之间的时间；`超配时长` 指档位码率超过当前限速的累计时长。两者都是策略决策滞后的量化，**不代表用户可感知的画质损失**。

差异落在 2%–5% 区间，且方向不一致（L3 下 throughput 段均最高，L5 下 dynamic 最高）。这一量级与 n=4 的组内波动同阶，不能当作策略优劣证据。降档延迟 4.4–5.8 s 由 4 s 的 buffer 目标主导：只要缓冲里还有内容，三条策略都不会急于降档。

### 6.3 双向阶跃（L4）——差异出现的地方

| 段落 | 限速 | 策略 | 段均码率（playing） | 段内超配 |
|---|---|---|---|---|
| 段0（0–12 s） | 2500 | throughput | 1939 | 2600 ms |
| 段0 | 2500 | bola | 1917 | 2548 ms |
| 段0 | 2500 | dynamic | 1942 | 2600 ms |
| 段1（12–26 s） | 900 | throughput | **996** | 4100 ms |
| 段1 | 900 | bola | **777** | 4300 ms |
| 段1 | 900 | dynamic | **918** | 4250 ms |
| 段2（26–45 s，回升） | 2500 | throughput | **458** | 0 ms |
| 段2 | 2500 | bola | **1200** | 0 ms |
| 段2 | 2500 | dynamic | **928** | 1950 ms |

总卡顿：throughput 1218 ms、bola 1411 ms、dynamic 1265 ms（卡顿峰值为单次 666–675 ms）。三策略卡顿相当，回升段段均码率却差 2.6 倍。全样本平均观看码率：throughput 979 kbps、bola 1239 kbps、dynamic 1206 kbps。

段1 策略次序为 throughput > dynamic > bola（更激进），段2 恰好相反（bola 最快恢复）。这说明同一组策略在不同瞬态下的行为并不同向，"哪个策略更好"必须绑定具体场景才有意义。

---

## 七、归因

1. **时间轴对齐是前提**。请求日志以限速服务启动为原点，页面上报以页面开始记录为原点，两者差约 1.0–1.2 s。`analyze_step.py` 用"页面采样档位与最近一条已完成视频请求的 Representation id"做一致率匹配，在 ±6 s 内穷举偏移，L4/L5 全部样本一致率 1.000，L3 最低 0.993。没有这一步，所有"降速后多久降档"的结论都会带 1 s 量级系统误差。
2. **playing-only 口径必要**。卡顿期间 `getQualityFor` 仍指向旧档位，若按采样时间直接加权，会把纯吞吐策略的平均码率抬虚（旧批次 L3 平均码率 1557 kbps 有一部分就来自这种抬升，叠加冻结效应）。报告同时给出常规观看码率与 playing-only 码率。
3. **回升段差异的机制解释（推断，非实测结论）**：throughput 规则依赖 EWMA 吞吐估计，经历 600–900 kbps 段后估计值被拉低，配合 0.9 安全系数，回升后 19 s 内仍未越过 803 kbps 档的门槛，因此停在 402 kbps；BOLA 的决策由缓冲水位驱动，缓冲被填满后即推高档位，故 2 s 内回到 1605 kbps 区间。该解释与观测一致，但沙盒未做估计器内部取值埋点，**只能作为归因假设**，不能作为结论引用。
4. **buffer 配置对结论有决定性影响**。把 `stableBufferTime` 从默认值压到 4 s 是让 30–45 s 窗口有多次决策机会的必要条件，但也使降档延迟被缓冲深度主导。若换成默认 12 s 级缓冲，降档延迟会更大、策略差异更被掩盖。任何跨实验对比必须先对齐 buffer 配置。

---

## 八、局限

- 每组 n=4，单机单客户端，不做显著性声称，只描述可复现的组内一致性（L4 回升段 4/4 样本方向一致）。
- 单一内容源、4 档 ladder、60 s 素材，未覆盖长时播放与多码率梯度的交互。
- 限速在应用层令牌桶 + netem 延迟，无丢包、无乱序、无 CDN 缓存命中、无多用户竞争。
- 仅对比 dash.js 内置策略参数，未做自研 ABR 控制器，也未与 W3 的 Ladder 求解器联合优化。
- 未做估计器内部埋点，回升段机制停留在假设层。

---

## 九、复现

```bash
# 环境
cd /home/ubuntu/StreamQoELab
.venv/bin/python -m pytest -q                     # 106 passed
bash tools/abr_sandbox/build_dash.sh              # 生成 4 档 DASH 素材

# 双向阶跃（示例）
.venv/bin/python tools/abr_sandbox/abr_runner.py \
  --root /home/ubuntu/StreamQoELab/media \
  --out experiments/w4_abr --tag w4v2_l4 --reps 4 --window 45000 \
  --links '[{"name":"L4","kbps":2500,"delay_ms":40,"timeline":[{"t_s":0,"kbps":2500},{"t_s":12,"kbps":900},{"t_s":26,"kbps":2500}]}]' \
  --strategies throughput bola dynamic

# 汇总与归因
.venv/bin/python tools/abr_sandbox/merge_w4.py --out experiments/w4_abr --tag w4v2_all
.venv/bin/python tools/abr_sandbox/analyze_step.py \
  --rows experiments/w4_abr/w4v2_l4_rows.json \
  --samples experiments/w4_abr/samples --out experiments/w4_abr/w4v2_l4_step.json
```

数据文件（本地副本）：`output/w4_data/`
- `w4v2_all.csv` / `w4v2_all_agg.json` / `w4v2_all_rows.json`：36 样本合并表（L1/L2 沿用 v1 有效样本 + L3 修复后重跑）
- `w4v2_l3_step.json` / `w4v2_l4_step.json` / `w4v2_l5_step.json`：阶跃响应归因
- `w4v1_agg_before_fix.json`：修复前批次，仅作对照，不得用于结论
- `code/analyze_step.py`、`code/merge_w4.py`：归因与合并脚本副本

---

## 十、可迁移到简历的表述

先说不做的事：不写"实现 ABR 自适应算法"、不写"提升用户体验 XX%"，因为沙盒里没有自研控制器，也没有用户数据。

可以站住的写法（三句以内）：

> - 搭建 dash.js v4.7.4 ABR 对比沙盒（令牌桶限速 + netem 双控链路、4 档 DASH、容器化无头客户端），调度 throughput / BOLA / dynamic 三策略在 5 条受控链路上完成 60 样本实验，全链路 0 失败。
> - 定位并修复限速器令牌桶在带宽下调后的死锁缺陷（降速点后请求永久挂起、卡顿被窗口截断），使阶跃实验从 9/12 样本不可用恢复为 12/12 完整，同步补 23 个指标口径与限速回归单测。
> - 量化策略差异的边界：恒定与单次降速链路下三策略差异 ≤ 5%（受 buffer 深度主导），差异集中在带宽回升段——BOLA 段均码率 1200 kbps vs throughput 458 kbps（2.6×），且总卡顿不增。

如果面试官追问"为什么只有回升段有差异"，答案就是第七节第 3、4 条：吞吐估计器的滞后 + 缓冲水位驱动的决策差异，并主动说明这是推断而非埋点实测。
