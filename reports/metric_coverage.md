# 标准指标覆盖矩阵

已实测 **7** 项，仅模型推算 **2** 项，未测 **4** 项（共 13 项）。本表由 `src/orchestrator/analyze.py` 生成，通过 `python src/orchestrator/analyze.py --coverage [--batch <批次>]` 刷新。

> 空白处不填 0，也不填估算值。未测就是未测，原因写在表里——把缺测指标估一个数填上去，比缺测本身危害更大。
>
> 三档状态：**MEASURED** = 采集器直接测得；**MODEL_ONLY** = 由模型在明确假设下推算，写进报告必须带「模型」二字；**NOT_MEASURED** = 既无数据、也无可靠模型。

## 已测量（有本仓库字段直接支撑）

| 标准指标 | 单位 | 本仓库字段 | 批次内非空 | 口径限制 |
|---|---|---|---|---|
| 首帧解码延迟 | ms | `first_decode_ms` | 15/15 | — |
| 会话建立时延（RTSP 握手） | ms | `seg_session_setup_ms` | 15/15 | — |
| 首包时延 | ms | `first_packet_ms` | 15/15 | 含等待下一个 IDR，不是纯 RTT；拆解见 summary.md 三段表 |
| 稳态帧率（窗口实测） | fps | `window_fps` | 15/15 | — |
| 交付率 | ratio | `delivery_ratio` | 15/15 | 会被长首帧稀释，必须与 window_fps 一起读 |
| 服务端丢帧数 | frames | `server_discard_frames` | 15/15 | 第三方观测（MediaMTX server.log），只证明服务端丢了帧，不证明用户看到卡顿 |
| packet_loss_pct（中继侧 RTP 丢包率） | % | `relay_effective_loss_pct` | 12/15 | v0.6 B5 已做：RTSP over UDP + rtsp_udp_relay 在 RTP 路径按概率丢包，0%/1%/3% 三档 + UDP 直连对照，实测值写入 proxy_stats.json。边界：只丢 RTP（RTCP 无条件转发）、均匀独立丢包（无 burst/reorder）、注入点在中继而非网卡。此值等于中继侧实际丢包率，不等于客户端端到端丢包率（见下一条 e2e_packet_loss_pct）。 |

## 仅模型推算（MODEL_ONLY，禁止写成实测）

| 标准指标 | 单位 | 模型字段 | 批次内非空 | 模型假设与不可宣称的边界 |
|---|---|---|---|---|
| rebuffering_ratio（重缓冲时长占比） | ratio | `rebuffering_ratio` | 15/15 | 值为 player_model.py 在恒定播放速率假设下的模拟结果，不是播放器实测；未包含解码前缓冲、渲染队列、vsync 提交、A/V 同步与自适应码率切换 |
| stall_count（卡顿次数） | 次 | `stall_count` | 15/15 | 同 rebuffering_ratio：卡顿事件来自模型对缓冲水位触底次数的统计，非播放器实测 |

## 未测量（无字段、或仅有不等同的近似）

| 标准指标 | 近似字段 | 近似是否等同 | 缺测原因 | 计划 |
|---|---|---|---|---|
| TTFF（首帧显示） | `first_decode_ms` | **不等同** | first_decode_ms 的终点是 decode() 返回帧，早于播放器渲染/合成器提交；缺少显示侧证据（PTS 上屏、vsync 提交、合成器帧计数） | v0.4 起 player_model 给出 startup_delay_ms（起播延迟模型值），可作为 TTFF 上界的模型估计；但要称 TTFF 仍需显示侧证据（合成器/vsync），故本行维持未测 |
| avg_bitrate_kbps（客户端实际接收码率） | 无 | **不等同** | 只有经过代理的档位有 bytes_s2c 计数，normal 档直连无字节统计；且代理侧计数不等于客户端实际收到字节（受 TCP 重传/缓冲影响） | 在采集器侧统计 demux 出的 packet.size 累计，按窗口求平均 |
| e2e_packet_loss_pct（客户端端到端丢包率） | 无 | **不等同** | 客户端侧只记录解码帧与 PTS，未统计收到的 RTP 序号，因此回环内核缓冲溢出、UDP 校验失败等链路尾部丢包未被单独计数；现有 relay_effective_loss_pct 是注入点丢包率，不能顶替端到端丢包率。 | 可选：在采集器侧解析 RTP 序号做收包缺口统计（需改 PyAV 自定义 IO），或在两端同时抓包比对；当前不作为必修项。 |
| jitter_actual_ms（到达间隔抖动） | 无 | **不等同** | 只记录了施加的抖动配置值，未统计包到达间隔分布（需要 per-packet 时间戳序列） | 采集器增加 packet 到达时间序列后统计 P95-P50 / 标准差 |

## 本批次的数据缺口

- 无：所有标记为已测的字段在本批次中都有非空值。

## 与其他文档的关系

- 可信度分级（哪一级证据能支撑什么结论）：`docs/MEASUREMENT_TRUST_MATRIX.md`
- 帧计数可信度：`reports/decoder_verification.md`
- 首帧口径与不可比边界：`docs/VERIFICATION_v0.3.md`
