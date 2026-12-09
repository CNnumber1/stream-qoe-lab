# 标准指标覆盖矩阵

已测 **6** 项，未测 **6** 项（共 12 项）。本表由 `src/orchestrator/analyze.py` 生成，通过 `python src/orchestrator/analyze.py --coverage [--batch <批次>]` 刷新。

> 空白处不填 0，也不填估算值。未测就是未测，原因写在表里——把缺测指标估一个数填上去，比缺测本身危害更大。

## 已测量（有本仓库字段直接支撑）

| 标准指标 | 单位 | 本仓库字段 | 批次内非空 | 口径限制 |
|---|---|---|---|---|
| 首帧解码延迟 | ms | `first_decode_ms` | 25/25 | — |
| 会话建立时延（RTSP 握手） | ms | `seg_session_setup_ms` | 25/25 | — |
| 首包时延 | ms | `first_packet_ms` | 25/25 | 含等待下一个 IDR，不是纯 RTT；拆解见 summary.md 三段表 |
| 稳态帧率（窗口实测） | fps | `window_fps` | 25/25 | — |
| 交付率 | ratio | `delivery_ratio` | 25/25 | 会被长首帧稀释，必须与 window_fps 一起读 |
| 服务端丢帧数 | frames | `server_discard_frames` | 25/25 | 第三方观测（MediaMTX server.log），只证明服务端丢了帧，不证明用户看到卡顿 |

## 未测量（无字段、或仅有不等同的近似）

| 标准指标 | 近似字段 | 近似是否等同 | 缺测原因 | 计划 |
|---|---|---|---|---|
| TTFF（首帧显示） | `first_decode_ms` | **不等同** | first_decode_ms 的终点是 decode() 返回帧，早于播放器渲染/合成器提交；缺少显示侧证据（PTS 上屏、vsync 提交、合成器帧计数） | B4 播放器缓冲模型 + 独立播放器（mpv/GStreamer）交叉验证后才可称为 TTFF |
| rebuffering_ratio（重缓冲时长占比） | 无 | **不等同** | 需要播放器侧缓冲水位/卡顿时长，当前采集的是解码器帧数，没有缓冲状态 | B4：player_model.py 记录缓冲水位与 stall 区间 |
| stall_count（卡顿次数） | 无 | **不等同** | 同 rebuffering_ratio：无缓冲状态即无卡顿事件定义，不能事后由帧数反推 | B4 |
| avg_bitrate_kbps（客户端实际接收码率） | 无 | **不等同** | 只有经过代理的档位有 bytes_s2c 计数，normal 档直连无字节统计；且代理侧计数不等于客户端实际收到字节（受 TCP 重传/缓冲影响） | 在采集器侧统计 demux 出的 packet.size 累计，按窗口求平均 |
| packet_loss_pct（链路丢包率） | 无 | **不等同** | RTSP over TCP 下丢包被重传掩盖，代理也无法真实丢包（loss_supported=false） | B5：RTSP over UDP + netem 等效丢包注入，1%/3% 两档 + normal 对照 |
| jitter_actual_ms（到达间隔抖动） | 无 | **不等同** | 只记录了施加的抖动配置值，未统计包到达间隔分布（需要 per-packet 时间戳序列） | 采集器增加 packet 到达时间序列后统计 P95-P50 / 标准差 |

## 本批次的数据缺口

- 无：所有标记为已测的字段在本批次中都有非空值。

## 与其他文档的关系

- 可信度分级（哪一级证据能支撑什么结论）：`docs/MEASUREMENT_TRUST_MATRIX.md`
- 帧计数可信度：`reports/decoder_verification.md`
- 首帧口径与不可比边界：`docs/VERIFICATION_v0.3.md`
