# Stream QoE Lab

> **当前结论版本：`docs/FINDINGS_v0.15.md`**（2026-12-10，把 v0.14 剩下的那个「0.38~0.40s 黑箱」拆成可命名项：① `player.html` 硬编码的起播静默实测 **300.2±0.1ms**（`raf2_to_t0_ms` 在 batch18b 的 12/12 次样本上都是 300.1~300.3ms，自身几乎不抖动（v0.15.1 扩到 72 条后改为「标称 300ms、71/72 在 ±1ms、偶发 +10ms 级延后」，不再宣称零抖动）），两帧 rAF 1.6~41ms、`load→rAF` 间隙 5~35ms；② **`nav_to_click_ms` 在 >=20ms 延迟档上的「平台」是假象**——`page_load_ms` 同期从 92.5 涨到 371.2ms，`probe_leg_ms` 从 510.0 跌到 344.8ms，两者相抵，所以它看起来「饱和」；同一现象在旧探针里就是偶发 +220~325ms 冲高（15 次里 5 次）；③ 换成干净分量后，**`page_load_ms` = 2.828×delay + 80.1（R²=0.966）**，而 `nav_to_click_ms` 只有 **R²=0.394**，这是「用哪个量做延迟归因」的量化依据；④ 三段分解给出 **`net_load_ms` = up+down = 1.857×delay + 20.6（R²=0.974）**，独立复现 v0.13 抓包的「新连接 = 2×delay」，其中 `up`（请求→首字节）斜率 1.017×delay、R²=0.950 也就是 1×delay；⑤ v0.14 的 0.4s 现在逐项对上：**300.2ms 探针静默 + ≈60ms Chrome 导航准备（`requestStart` 截距 59.5ms）+ ≈20ms 帧调度 ≈ 380ms**，所以它不该说成「页面渲染成本」；⑥ 遗留一处**明确未定性**：`requestStart` 随延迟涨 0.970×delay、R²=0.870，已排除 DNS/TLS（IP 直连、明文 HTTP），但机制未定，因此只把它从可归因链路里剔除、不宣称成因。旧结论仍有效：台阶以 `docs/FINDINGS_v0.9.md` 为准，渲染侧基线 `docs/FINDINGS_v0.8.md`，RTSP 采集口径 `docs/FINDINGS_v0.6.md`，采集器 `COLLECTOR_VERSION = v0.4`）。
> 测量可信度验证：`docs/VERIFICATION_v0.3.md`；可信度分级：`docs/MEASUREMENT_TRUST_MATRIX.md`；
> 指标覆盖矩阵：`reports/metric_coverage.md`。
>
> 正式批次：`experiments/batch05_v04`（5 档 × 5 次 × 20s = 25 次，全部 ok，统一 `--warmup 2.0`）。
> 跨项目批次：`experiments/batch06_cross`（2 网络上限 × 2 源码率 × 2 次 × 20s = 8 次，全部 ok）。
> 丢包批次：`experiments/batch08_udp_seed`（5 档 × 3 次 × 20s = 15 次，全部 ok，每档独立随机种子）。
> 渲染侧基线：`experiments/batch10_extend`（12 源 × 5 档 + 6 限速档，332 条 ok）。
> 链路整形批次：`experiments/batch11_netem`（内核 netem，5 素材 × 2 带宽档主实验 + 17 条单因素样本，Linux 侧实测）。
> 重复性复核批次：`experiments/batch12_repeat`（单因素 delay/loss 每档 30~40 次，210 次运行 0 失败，raw CSV/JSON 全量入库）。
> 曲线加密批次：`experiments/batch13_delay_fine`（delay 补 30/40/60/80ms 四档 ×10 次；复合档每素材 10 次，并入 b12 后 12 次；140 次运行 4 次 page_timeout，已按右删失记录）。
> 拐点细查批次：`experiments/batch14_knee_b75`（delay 补 25ms ×10；100kbit 高档素材单独复测 n=10；新增 75kbit 档五素材 ×10；70 次运行 5 次失败，全部落在 75kbit 高档素材）。
> 播放器超时补测：`experiments/batch15_player_timeout`（75kbit 高档素材用 `--player-timeout 90000` 补 10 次，10/10 成功，暴露 25~33s 长尾）。
> client 侧抓包：`experiments/batch16_pcap`（2 档 × 3 rep，netns 内 `tcpdump` 抓 808 个报文、0 dropped；逐连接时序 `summary_pcap.csv`、t0 对齐分解 `alignment_t0.csv`，解析脚本 `analyze_pcap.py`）。
> 端到端口径：`experiments/batch17_endtoend`（复用 batch12/13/14 的 delay 单因素 raw JSON，9 档 120 次运行、0 新测量；`e2e_curve.csv` 逐档 n/TTFF/nav→t0/e2e 的 mean·P50·P90·sd，`fit_e2e.csv` 段拟合，脚本 `analyze_e2e.py`；额外输出扣除探针 300ms 静默的 `e2e_net_ms` 列，`--silence-ms` 可调）。
> 端到端拆解批次：`experiments/batch18_navtiming`（135 次运行 0 失败：delay 0/20/30/50/80/100ms ×6 + rAF 打点验证 12 次 + batch18d 复核 6 档 ×12 次；新增 `page_load_ms`/`requestStart`/`raf1`/`raf2`/`raf_gap_ms`/`raf2_to_t0_ms` 等探针字段，把「端到端比 TTFF 高 0.4s」拆成 300.2ms 硬编码 + ≈60ms Chrome 导航准备 + ≈20ms 帧调度；`nav_breakdown.csv` 135 条逐样本三段分解、`summary.csv` 17 档 ×9 指标，脚本 `analyze_nav.py`）。
>
> **口径不可混用：**
> - `docs/FINDINGS_v0.2.md`：v0.2 口径的历史结论（`batch02_20261208`）。其**首帧绝对值**与 v0.3 及以后不可比
>   （受 GOP 相位支配），但档间规律一致。
> - `docs/FINDINGS_v0.3.md`：v0.3 口径（`batch03_v03`）。修正 B 帧尾帧丢失、增加服务端独立观测、
>   把预热窗口显式化，给出首帧延迟三段拆解。
> - `docs/FINDINGS_v0.4.md`：v0.4 口径。**未改动 v0.3 的任何字段口径**，在同一批次上新增逐帧轨迹
>   `frames.csv` 与播放器缓冲模型（`MODEL_ONLY`），首次给出卡顿次数/重缓冲占比，
>   并逐档列出与 v0.3 的一致性差异（首帧 ≤0.4%）。
> - `docs/FINDINGS_v0.5.md`：**不改任何 v0.4 的采集口径**，新增多源档位（档位可声明 `src`，
>   未声明回落合成源）、两条真实内容素材、`select_rung.py` 选档查表，并与 P1 的编码契约
>   （`ladder_contract.json`）打通，给出「源码率 vs 网络容量」的卡顿开关结论。
>
> - `docs/FINDINGS_v0.6.md`：**不改 v0.5 的任何采集口径**，新增 `src/control/rtsp_udp_relay.py`（RTSP 应用层代理 + RTP/UDP 中继），把丢包从 `planned` 变成可实测：0%/1%/3% + UDP 直连对照，中继侧实测丢包率与客户端 PTS 断裂均落盘；同时修掉丢包率口径猜测、no_relay 端口错连、三次重复共用同一种子三处缺陷。端到端丢包、burst 丢包、真实卡顿仍未做。
> - `docs/FINDINGS_v0.7.md`：**另一条测量链路**（浏览器渲染侧，不复用上面 RTSP 采集口径）。`tools/render_probe/` 用限速 HTTP Range 服务 + 无头 Chrome 的 `requestVideoFrameCallback` 采首帧呈现时刻，`batch09_ttff` 给出低带宽样本结论（同码率不同内容 TTFF 差约 3 倍），当时把起播字节表述为「约 34KB 下限」。
> - `docs/FINDINGS_v0.8.md`：**当前版本**。扩到 12 源 × 5 档、限速档扩到 6 档后修正 v0.7 的口径：起播字节不是「下限 + 连续上升」，而是 **32KiB 读块的整数倍台阶**（`B ≈ 31.91n + 1.00 KiB`，n=1,2,3,4,6，残差 max 4.08%），34KB 只是 n=1 档；首关键帧只能预判台阶量级，`ceil(首关键帧/32KiB)` 解释不了 n。同时修掉 runner 的 headless Chrome 孤儿进程泄漏。
> - `docs/FINDINGS_v0.9.md`：**台阶结构结论版本**。把限速从服务端应用层搬到**内核 netem**（`veth-host` egress）、服务端 `--kbps 0`，5 档素材反解 B = 34.9 / 69.7 / 102.4 / 134.5 / 201.5 KiB，台阶归属 n = 1/2/3/4/6 与 v0.8 逐条一致（B 偏差 +4.6%~+9.4%，TTFF 绝对值 +5%~+14%），排除「台阶是限速实现产物」这一替代解释。**不改 v0.8 任何测量口径**。
> - `docs/FINDINGS_v0.10.md`：历史版本（被 v0.11 覆盖 delay 敏感度与复合档两处表述）。把 v0.9 的单因素档从 2~3 次重复提到 30~40 次（210 次运行、0 失败）：delay 20ms 在噪声内（Δmean +0.8ms，σ 25.5ms，该档 dropped=0），50/100ms 系统性平移 +44.6/+132.0ms 且敏感度超线性；loss 只抬尾部不动中位数（四档 P50 差 ≤16ms），重尾 8/120 且与丢包率无显著单调关系（Fisher p ≥ 0.21）——**修正** v0.9「5% 才出重尾」的读法。另定为红线：复合档（rate+delay+loss）每档重复不足时不得反解 B。**不改 v0.8/v0.9 任何测量口径**。
> - `docs/FINDINGS_v0.11.md`：历史版本（被 v0.12 覆盖拐点区间、删失判断与 B 反解口径三处表述）。补 v0.10 的两处空档：① delay 曲线加密到 0/20/30/40/50/60/80/100ms 八点（30/40/60/80ms 各 10 次），拐点落在 **20~30ms 之间**，≥30ms 段最小二乘斜率 **1.815 ms TTFF / ms 单向下行延迟**（截距 2611.7ms，R²=0.980），全 8 点为 1.496/0.934 —— 对外引用斜率取 ≥30ms 段；② 复合档（rate+40ms+1% loss）每素材重复 2→12 次，B 反解 44.1/54.0/97.8/156.3/215.4 KiB **随素材码率单调上升、跨素材相差 5 倍**，判定离散来自素材差异而非重复不足，v0.10 的复合档红线保留并加强；③ 新记录 100kbit 档 `h264_3000k_9480678073` 4/10 次 `page_timeout` 属 **≥30s 右删失**，该素材 mean 偏低、B 只作下界，今后复合档报数须附删失次数。**不改 v0.9/v0.10 任何测量口径与反解公式**。
> - `docs/FINDINGS_v0.12.md`：历史版本（§1.2 的往返换算已被 v0.13 撤回，其余结论有效）。补 v0.11 的三处空档：① delay 在 20/30ms 之间插 25ms 档（10 次），Δmean **−5.3ms**、在该档 σ=13.2ms 以内，**拐点由 20~30ms 收到 25~30ms**，≥30ms 段斜率 1.815 ms/ms（R²=0.980）不变、全 9 点 1.548/0.925（单位是 ms TTFF / ms 单向下行延迟；其中「换算等效串行往返数 K≈0.91」的表述已由 v0.13 抓包撤回，斜率不承载往返结构信息）；② 新增 75kbit 复合档（五素材 ×10 次）得到 B 的**第二组独立反解**，与 100/150 对交叉校验：**P50 口径最大差 2.9%（四个素材 ≤1.2%），mean 口径最大差 38.2%**（源于单次长尾摊到 B 上约 20KiB），据此**定为口径：复合档反解 B 一律用 P50、不用 mean**，P50 口径 B = 34.6/69.6/102.0/134.6/201.5 KiB，台阶归属 n≈1.08/2.17/3.19/4.21/6.30 与 v0.9 一致；③ **撤回** v0.11 的「100kbit 档 4 次 `page_timeout` 属 ≥30s 右删失」——单独复测 10/10 成功、中位数 16.56s，原判断系偶发失败误记为删失（教训：`page_timeout` 只有单独复测仍复现才可当右删失）；④ 新识别 `player.html` 内 **25s 硬超时**为独立于 runner 的第二层删失源，已加 URL 参数 `ptimeout` 与 `runner.py --player-timeout`（默认仍 25000，历史批次口径不变），补测后该档真实 mean 23872.2ms / P50 22224.6ms / P90 28489.4ms。**不改 v0.9/v0.10/v0.11 任何测量口径与反解公式**。
> - `docs/FINDINGS_v0.13.md`：历史版本（§3 结论 2 的「低估约 2 倍」已被 v0.14 撤回并量化，其余结论有效）。只用 client 侧抓包补一件事：首帧前的网络关键路径。① 每次 rep 稳定 4 条 TCP 连接（probe / page / media / other），**media 只有 1 条串行事务**（35.9~39.6KB，6/6 次），排除「多段串行 Range 导致多次往返」；② 单向 delay 的贡献按层数：**已有连接上「请求→首字节」= 1×delay**（0.5→97.2ms）、**新连接 SYN→首字节 = 2×delay**（10.6→199.4ms），因此**撤回** v0.12 的 `K = slope/2`，1.85 ms/ms 仅作 30~100ms 区间经验斜率（100ms 单档实测 1.33 ms/ms，斜率非常数）；③ 对齐 `t0` 后 TTFF 的 +133.0ms 可拆为 79ms（media 首字节推后，1 段）+ 54ms（起播字节传输段拉长），**且 nav→t0 另有 +283ms 完全不进 TTFF**，只报 TTFF 会低估用户首屏等待。抓包 0 dropped。**不改 v0.9~v0.12 的测量口径**。
> - `docs/FINDINGS_v0.14.md`：历史版本（其中「0.38~0.40s 来源不明」已由 v0.15 逐项拆开，`nav_to_click_ms` 的定标降级结论保留并被量化，其余有效）。把「只报 TTFF 会低估首屏」换成两个数：① 端到端比 TTFF **恒定高 0.68~0.70s**（≥30ms 截距差 682ms，100ms 档 700.8ms），是页面加载成本、不随 delay 变；② ≥30ms 段 e2e 斜率 1.994 vs TTFF 1.814（**+9.9%**），全段 3.078 vs 1.548（1.99 倍）的翻倍来自 0→20ms 的 `nav→t0` 跳变（R² 0.44），非斜率效应；③ **撤回**「低估约 2 倍」，并因两个同 20ms 档差 50ms > 该段 delay 效应 13ms，把 `nav_to_click_ms` 降级为**只能定标**。**不改任何测量口径**。
- `docs/FINDINGS_v0.15.md`：**当前版本**。把 v0.14 的 0.4s 黑箱拆开并量化「该用哪个量做延迟归因」：① 硬编码起播静默实测 **300.2±0.1ms**（12/12），探针段其余为 1.6~41ms 两帧 rAF + 5~35ms 调度间隙；② **`nav_to_click_ms` 在 >=20ms 的「平台」是假象**（`page_load_ms` 92.5→371.2 与 `probe_leg_ms` 510.0→344.8 相抵），旧探针下该段偶发 +220~325ms 冲高（15 次 5 次）；③ `page_load_ms` = **2.828×delay + 80.1（R²=0.966）** vs `nav_to_click_ms` **R²=0.394**；④ 三段分解出 **`net_load_ms` = 1.857×delay + 20.6（R²=0.974）= 2×delay**，独立复现 v0.13 抓包结论，`up` 单独为 1.017×delay（R²=0.950）；⑤ 0.38~0.40s 逐项对上 300.2 + 59.5 + ≈20ms，**不得再说成页面渲染成本**；⑥ `requestStart` 的 0.970×delay 机制**未定性**，已剔除出可归因链路。**不改 v0.8~v0.14 任何测量口径与反解公式**。**v0.15.1 复核（batch18d，六点各 12 次、共 72 条）**：①~⑥ 全部复现（`page_load_ms` 2.734×delay、R² 0.975；`nav_to_click_ms` R² 0.491；`net_load_ms` 1.820×delay、R² 0.973），并新增两条可引用结论——`probe_leg_ms` 在 ≥30ms 段是稳定负趋势（斜率 -2.396、R² 0.938），说明探针腿被压缩而非噪声；`e2e_ms` 在 ≥30ms 段斜率两批独立复现为 1.994 / 1.990。同时修正 ① 的抖动口径：72 条中 1 条 310.7ms。
- `batch01_20261208` 的限速档位因限速器实现缺陷作废，两批对比见 `reports/batch01_vs_batch02.md`。


受控网络环境下的一次点播播放质量（QoE）测量与归因实验平台。

目标只有一个：在网络条件被精确控制、测量口径被明确写下、实验可被重复执行的前提下，
回答"这一次播放异常，是网络侧哪一类变化造成的，证据是什么"。

本仓库不包含、也不宣称包含：线上业务数据、真实用户主观评分、生产环境部署。
所有结论的适用范围仅限本实验环境，边界写在 `docs/FINDINGS_v0.2.md` 与 `docs/VERIFICATION_v0.3.md`。

---

## 1. 当前状态（v0.15）

| 环节 | 状态 | 说明 |
|---|---|---|
| 固定测试媒资 | 完成 | ffmpeg 合成 1080p30 10s，关键帧间隔 1.0s，SHA256 记录在 `media/manifest.json` |
| 真实内容素材（v0.5） | 完成 | 取自 P1 的 KoNViD-1k 序列，同内容重采样为 1080p30，libx264 CBR 1500k / 3000k 两档（实测 1554.3 / 3123.8 kbps），`has_b_frames=2` |
| RTSP 服务端 | 完成 | MediaMTX v1.22.1，`config/mediamtx.yml` 自 v0.6 起同时开 RTSP/TCP 与 RTSP/UDP（TCP 档位不受影响） |
| 推流 | 完成 | ffmpeg `-re -stream_loop -1 -c copy`，推流侧始终直连服务端 |
| 可控网络劣化 | 完成（延迟/抖动/带宽） | 用户态代理 `src/control/netem_proxy.py`，不改系统网络栈 |
| 丢包劣化（v0.6） | **完成（真实丢包）** | `src/control/rtsp_udp_relay.py`：RTSP 应用层代理 + RTP/UDP 中继，按概率丢弃 RTP 包并计数；0%/1%/3% 三档 + UDP 直连对照，见 `docs/FINDINGS_v0.6.md`、`reports/batch08_udp_loss.md` |
| 客户端采集 | 完成（首帧类 + 帧率类） | PyAV 显式区分 t0/t1/t2/t3；v0.3 增加显式 flush 与窗口实测 fps；v0.4 追加逐帧轨迹 `frames.csv` |
| 服务端独立观测 | 完成（v0.3） | 解析 MediaMTX `server.log`：推流上线、RTP 重封装、读端丢帧数 |
| 采集器帧计数验证 | **完成（v0.3）** | 已知帧数合成源对照 ffprobe，偏差 0；见 `reports/decoder_verification.md` |
| 卡顿/重缓冲测量 | 模型推算（v0.4） | `src/orchestrator/player_model.py` 按恒定 1x 播放速率 + 起播缓冲推算，状态 `MODEL_ONLY`，**不是播放器实测**；见 `docs/FINDINGS_v0.4.md` 第 4 节 |
| 跨项目选档查表（v0.5） | 完成 | `src/orchestrator/select_rung.py` 读 P1 契约 + 本批实测，只做精确匹配、不插值、不内置阈值；见 `docs/FINDINGS_v0.5.md` 第 4 节 |
| P1 编码契约消费（v0.5） | 完成 | 从 `ladder_contract.json` 取 VMAF 与实测码率；契约未覆盖的档位标 `OUT_OF_CONTRACT`，质量列留空 |
| 渲染侧首帧探针（v0.7） | 完成 | `tools/render_probe/`：HTTP Range 限速服务 + 无头 Chrome `requestVideoFrameCallback` 采首帧呈现时刻；`experiments/batch09_ttff` 低带宽基线；见 `docs/FINDINGS_v0.7.md` |
| 起播字节台阶归因（v0.8） | **完成（修正 v0.7 口径）** | `experiments/batch10_extend`：12 源 × 5 档 + 6 限速档，台阶拟合 `B ≈ 31.91n + 1.00 KiB`，与 `32KiB/带宽` 理论台阶差 0.1~0.2%；见 `docs/FINDINGS_v0.8.md`、`reports/batch10_ttff_extend.md` |
| 链路层整形交叉验证（v0.9） | **完成（内核 netem）** | `experiments/batch11_netem`：netns + veth + `tc netem`，服务端 `--kbps 0` 不限速；台阶 n 归属与 v0.8 逐条一致，B 偏差 +4.6%~+9.4%；见 `docs/FINDINGS_v0.9.md`、`reports/batch11_netem_link.md` |
| 单因素劣化重复性复核（v0.10） | **完成（n=30~40）** | `experiments/batch12_repeat`：210 次运行、0 失败，raw CSV/JSON 全量入库；delay 20ms 在噪声内、50/100ms 系统性平移；loss 只抬尾部（P50 差 ≤16ms），重尾 8/120 与丢包率无显著单调关系；复合档 n=2 不得反解 B；见 `docs/FINDINGS_v0.10.md`、`reports/batch12_repeat.md` |
| delay 曲线加密与复合档重复度（v0.11） | **完成（delay n=10/档，复合档 n=12/素材）** | `experiments/batch13_delay_fine`：6 stage / 140 次运行，136 ok + 4 次 page_timeout 右删失，qdisc counters 逐档入库；delay 拐点收窄到 20~30ms、≥30ms 段斜率 1.815 ms/ms（R²=0.980）；复合档 B 44.1~215.4 KiB 随素材单调上升，跨素材不可比；见 `docs/FINDINGS_v0.11.md`、`reports/batch13_delay_fine.md` |
| 拐点细查与 B 第二组反解（v0.12） | **完成（delay n=10/档，75kbit 档 n=10/素材）** | `experiments/batch14_knee_b75` + `experiments/batch15_player_timeout`：3 stage + 补测共 80 次运行，75 ok / 5 失败（5 次全部为 75kbit 高档素材：2 次 `page_timeout` + 3 次 `timeout_25s`，已由 batch15 补测覆盖）；delay 拐点收到 25~30ms；B 双带宽对交叉校验 P50 口径 ≤2.9%；撤回 v0.11 的一处右删失误判；播放器 25s 硬超时已参数化；见 `docs/FINDINGS_v0.12.md`、`reports/batch14_knee_b75.md` |
| 首帧前网络关键路径抓包（v0.13） | **完成（client 侧 tcpdump）** | `experiments/batch16_pcap`：2 stage × 3 rep，netns 内抓 808 报文 0 dropped；每次 rep 仅 1 条 media 事务；「请求→首字节」= 1×delay、「新连接 SYN→首字节」= 2×delay；撤回 `K = slope/2`；TTFF 不含 nav→t0 的 283ms；见 `docs/FINDINGS_v0.13.md`、`reports/batch16_pcap.md` |
| 端到端首屏口径（v0.14） | **完成（复用历史数据，0 新测量）** | `experiments/batch17_endtoend`：delay 9 档 120 次；e2e 比 TTFF 恒定高约 **0.38~0.40s**（扣掉 `player.html` 硬编码的 **300ms 探针静默**后；不扣为 0.68~0.70s），20~25ms 即饱和；≥30ms 段斜率 1.994 vs 1.814（+9.9%），全段 3.078 vs 1.548 的翻倍来自 0→20ms `nav→t0` 跳变（R² 0.44）；撤回「低估约 2 倍」；`nav_to_click_ms` 降级为只能定标；见 `docs/FINDINGS_v0.14.md`、`experiments/batch17_endtoend/README.md` |
| 实验编排与归档 | 完成 | 每次实验唯一 ID，配置/日志/指标/代理实测统计全落盘；就绪改为日志事件判定 |
| 对照分析 | 完成 | `src/orchestrator/analyze.py`，输出 summary.csv / summary.md |
| 自动化测试 | 完成（v0.14） | `tests/` 113 条：限速器实测吞吐、解码帧计数一致性、汇总口径不变量、标准指标覆盖矩阵、播放器模型边界与接线、跨项目选档口径、RTSP 应用层代理与 UDP 丢包计数/口径、渲染侧起播字节反解与台阶拟合边界、runner 进程/profile 清理边界、batch12 分位/重尾/跨批次合并口径、batch13 delay 斜率拟合与复合档 B 反解口径（含 floor 分段拟合与缺档跳过）、播放器级超时参数（默认 25000 不变、页面读 URL 参数）、batch16 pcap 解析口径（双向归并/role 分类/请求→首字节/残缺 SYN/汇总）、batch17 端到端口径（分位插值/ok 与字段过滤/nav+ttff 求和/重复档加权合并/最小二乘退化/探针静默常量与 player.html 一致性）；`pytest -q` 113 passed（Windows / Linux 两侧一致） |
| 独立复核（网络时间线） | **未做** | 抓包受 Windows 回环 + Npcap 阻塞，见 `docs/VERIFICATION_v0.3.md` 第 5 节 |
| 独立复核（首帧时间口径） | **未做** | 需独立播放器（mpv/GStreamer）交叉验证 |

---

## 2. 环境要求

- Windows 11（本项目在本地 Windows 实测）
- Python 3.11，依赖 `av`（PyAV）
- ffmpeg（路径见 `src/orchestrator/run_experiment.py` 中的 `FFMPEG` 常量）
- MediaMTX v1.22.1，已解压在 `tools/mediamtx/`

安装依赖：

```powershell
python -m pip install -r requirements.txt        # 运行时：av
python -m pip install -r requirements-dev.txt    # 开发/测试：pytest + av
```

---

## 3. 目录结构

```
StreamQoELab/
├─ config/mediamtx.yml          # 实验专用服务端配置（仅 RTSP/TCP）
├─ media/                       # 固定测试媒资 + manifest（含 SHA256）
├─ src/
│  ├─ orchestrator/run_experiment.py   # 单次实验编排：起服务、劣化、推流、采集、归档
│  ├─ orchestrator/analyze.py          # 批次聚合分析
│  ├─ control/netem_proxy.py           # 用户态网络劣化代理（TCP 字节流：延迟/抖动/限速）
│  └─ control/rtsp_udp_relay.py        # RTSP 应用层代理 + RTP/UDP 中继（真实丢包，v0.6）
├─ experiments/<batch>/         # 按批次隔离，避免不同口径数据混在一起
│  ├─ exp_<时间戳>_<档位>_<序号>/
│  │  ├─ metrics.json           # 本次实验结果（含配置、指标、代理实测统计）
│  │  ├─ config.json            # 本次生效配置快照
│  │  ├─ server.log / publish.log / client.log
│  │  └─ proxy_stats.json       # 代理自报的转发字节数、连接数、生效参数
│  ├─ index.csv                 # 批次内逐次索引
│  ├─ samples.csv               # 分析后的逐次明细
│  └─ summary.csv / summary.md  # 聚合统计
├─ tools/
│  ├─ verify_decoder.py         # 已知帧数合成源对照 ffprobe，校验采集器帧计数
│  ├─ capture_once.py           # 抓包（依赖 Npcap，当前环境阻塞）
│  ├─ render_probe/             # 渲染侧首帧探针（v0.7~v0.9）：server.py / player.html / runner.py / analyze.py /
│  │                           #   netem.sh（容器内 eth0 整形）/ netem_lab.sh（netns+veth 整形，v0.9 实测所用）
│  └─ mediamtx/                 # MediaMTX v1.22.1
├─ reports/                     # 对外报告（decoder_verification.md/json、metric_coverage.md）与 archive/（根目录旧临时输出归档）
├─ tests/                       # pytest：限速器实测吞吐 / 解码帧计数一致性 / 汇总口径不变量 / 指标覆盖矩阵
├─ pytest.ini                   # 测试配置（testpaths = tests）
├─ requirements.txt             # 运行时依赖（av）
├─ requirements-dev.txt         # 开发依赖（pytest）
└─ docs/                        # 结论、边界、badcase、测量可信度矩阵
```

---

## 4. 快速开始

### 4.1 单档位跑 N 次

```powershell
cd D:\proj\7.实习项目\1.项目\2.StreamQoELab
python src/orchestrator/run_experiment.py --profile normal --repeats 5 --seconds 20 --batch batch01_20261208
```

参数：
- `--profile`：`normal` / `delay_200` / `jitter_100_50` / `rate_3500` / `rate_2000`；
  跨项目档位：`rate_2000_konvid1500` / `rate_2000_konvid3000` / `rate_3500_konvid1500` / `rate_3500_konvid3000`
  （网络上限 × 源码率，源码率由档位的 `src` 决定，未声明则回落到合成源）；
  丢包档位（v0.6，走 RTSP over UDP + 中继）：`udp_direct_konvid3000` / `udp_loss0_konvid3000` /
  `udp_loss1_konvid3000` / `udp_loss3_konvid3000` / `udp_loss3_konvid1500`。
  **一次只跑一个档位**，多档位对照时逐个调用并共用同一 `--batch` 与 `--warmup`
- `--repeats`：重复次数，对照实验建议 ≥5
- `--seconds`：客户端采集窗口，对照实验中必须所有档位一致
- `--batch`：批次名，数据落在 `experiments/<batch>/`，不同口径的数据不许混放
- `--warmup`：服务端就绪后到客户端启动的预热时长（秒，默认 2.0）。
  **这是影响首帧指标的关键实验条件**：源关键帧间隔 1.0s，改这个值会平移连接时刻在 GOP 内的相位，
  首帧可变幅度可达 0~1000ms。同一批对照实验必须使用同一个 `--warmup`，跨值结果不可比较。

### 4.2 聚合分析

```powershell
python src/orchestrator/analyze.py --batch batch01_20261208
```

### 4.3 校验采集器帧计数（独立工具对照）

```powershell
python tools/verify_decoder.py
```

生成 `reports/decoder_verification.json` / `.md`：用已知帧数的合成源对照 `ffprobe -count_frames`，
验证采集器帧计数是否正确。改动 `collect_client()` 后应先跑这一步再跑实验。

### 4.4 跑测试

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q          # 83 passed
```

若在受限环境下报 `PermissionError: ...\pytest-current`（pytest 收尾清理系统 Temp 被拒），
加 `--basetemp <可写目录>` 把临时目录指到别处即可，这不是测试失败。

六组测试钉住的都是"改坏了会静默变错"的地方：

| 测试 | 钉住什么 | 为什么值得测 |
|---|---|---|
| `tests/test_rate_limiter.py` | 令牌桶容量 = 100ms 目标流量、部分转发、**实测吞吐**误差 ≤35% | rate 档的全部结论都依赖"真的限到了 X kbps"；只回读配置不算证据 |
| `tests/test_frame_count.py` | v0.3 flush 后帧数 == 全量解码帧数；v0.2 少算量恰等于 flush 帧数 | 帧计数系统性低估会让 25 次实验"一致地错" |
| `tests/test_analyze_summary.py` | delivery_ratio / steady_fps / 三段拆解公式、旧批次回退标记、失败样本剔除、报告无判定词 | 汇总口径漂移后数字仍"看起来对"，但解释力消失 |
| `tests/test_metric_coverage.py` | TTFF 必须标未测且近似标"不等同"、未测项原因不可为空、已测字段在正式批次必须有值、`--coverage` 只读不改批次文件 | 把 `first_decode_ms` 写成 TTFF、给缺测项估个 0，是最容易让报告"看起来完整"的两步 |
| `tests/test_player_model.py` | 平稳输入不得算卡顿、断流不得被缓冲吞掉、缓冲可吸收短缺口、无轨迹必须 `NOT_MEASURED`、窗口尾部缺水不得漏算也不得重复计、`analyze.py` 接线到 model 表 | 播放器模型最危险的不是算错，而是"看起来很顺"——模型一旦偏乐观，卡顿结论就变成给劣化背书 |
| `tests/test_select_rung.py` | 目标码率只从文件名解析、契约查找精确匹配不插值、缺质量值不得当 0、无约束时不给结论、契约覆盖不到的档位不得报成「满足」 | 选档表最容易出的错不是算错，而是把"网络跑得动"读成"这档更好"——缺一个质量数字就悄悄变成推荐 |

素材 `media/src_1080p30_10s.mp4` 与两条 `src_konvid_*` 不入库，缺失时相关测试与档位会 skip / 提前报错而不是假装通过。

### 4.5 内核 netem 链路整形（Linux，v0.9）

把限速放到链路层（服务端应用层限速必须关掉，避免两层叠加）：

```bash
sudo tools/render_probe/netem_lab.sh up                    # 建 netns qoe + veth（10.9.0.1 / 10.9.0.2）
sudo tools/render_probe/netem_lab.sh apply --rate 100kbit --delay "20ms 10ms"

python tools/render_probe/server.py --root <素材目录> --port 18100 --host 10.9.0.1 --kbps 0
python tools/render_probe/runner.py --root <素材目录> --out <输出目录> \
  --media h264_200k_10132105415.mp4 --kbps 0 --reps 2 --port-start 18200 \
  --host 10.9.0.1 --chrome-wrap 'ip netns exec qoe' --ffprobe /usr/bin/ffprobe

sudo tools/render_probe/netem_lab.sh down                  # 收尾：拆 netns + veth
```

判据是 qdisc 计数器有真实包量（`tc -s qdisc show dev veth-host`），不是「命令没报错」；
宿主管理网卡（`ens32` / SSH）不受影响。完整设计与数据见 `docs/FINDINGS_v0.9.md`、
`experiments/batch11_netem/README.md`。曲线加密与复合档重复度见 `docs/FINDINGS_v0.11.md`、
`experiments/batch13_delay_fine/README.md`（同一链路、同一脚本，6 stage 一次后台串跑）。

---

## 5. 网络档位定义

单变量原则：每个档位只改一个维度，其余保持与 `normal` 一致。

| 档位 | 单向延迟 | 抖动 | 吞吐上限 | 相对源码率 | 设计意图 |
|---|---|---|---|---|---|
| normal | 0 | 0 | 不限 | — | 基线 |
| delay_200 | 200ms | 0 | 不限 | — | 只加延迟，检验启动时延 |
| jitter_100_50 | 100ms | ±50ms | 不限 | — | 延迟 + 到达时间抖动 |
| rate_3500 | 0 | 0 | 3.5Mbps | 86% | 轻度拥塞 |
| rate_2000 | 0 | 0 | 2.0Mbps | 49% | 重度拥塞 |

源码率由媒资决定：`media/src_1080p30_10s.mp4` 为 5,077,914 字节 / 10 秒 ≈ 4.06 Mbps。

跨项目档位（v0.5）不负责任何网络变量，只换源码率，用来观察「同一网络容量下源码率变化」：

| 档位 | 吞吐上限 | 源媒体 | 源码率（实测） | 设计意图 |
|---|---|---|---|---|
| rate_2000_konvid1500 | 2.0Mbps | `src_konvid_1080p30_1500k.mp4` | 1554.3 kbps | 受限网络 + 低码率源 |
| rate_2000_konvid3000 | 2.0Mbps | `src_konvid_1080p30_3000k.mp4` | 3123.8 kbps | 受限网络 + 高码率源（超容量） |
| rate_3500_konvid1500 | 3.5Mbps | `src_konvid_1080p30_1500k.mp4` | 1554.3 kbps | 轻度拥塞 + 低码率源 |
| rate_3500_konvid3000 | 3.5Mbps | `src_konvid_1080p30_3000k.mp4` | 3123.8 kbps | 轻度拥塞 + 高码率源 |

两条真实内容源同内容、同 1920x1080、同 30fps、同 10s、同 GOP 30，只有编码码率不同。

丢包档（v0.6）走 RTSP over UDP + `rtsp_udp_relay`，只改丢包率，源媒体按需指定：

| 档位 | 传输 | 配置丢包 | 源媒体 | 设计意图 |
|---|---|---|---|---|
| udp_direct_konvid3000 | UDP，不经中继 | 0% | `src_konvid_1080p30_3000k.mp4` | UDP 直连基线（隔离「中继本身」的影响） |
| udp_loss0_konvid3000 | UDP，经中继 | 0% | 同上 | 中继零丢包对照 |
| udp_loss1_konvid3000 | UDP，经中继 | 1% | 同上 | 轻度丢包 |
| udp_loss3_konvid3000 | UDP，经中继 | 3% | 同上 | 中度丢包 |
| udp_loss3_konvid1500 | UDP，经中继 | 3% | `src_konvid_1080p30_1500k.mp4` | 同丢包率下换低码率源 |

丢包率单位**恒为百分数**（`--loss-pct 1` 就是 1%），不做「小于 1 当小数」的猜测；
中继会把实际收到/丢弃的 RTP 包数与实测丢包率写进 `proxy_stats.json`，
报告只能引用实测值，配置值不能当证据。结论见 `docs/FINDINGS_v0.6.md`、`reports/batch08_udp_loss.md`。

---

## 6. 指标口径（重要）

指标口径决定了数字的含义。以下口径与 `src/orchestrator/analyze.py` 文件头一致，改口径必须同时改文档。

| 指标 | 定义 | 起止事件 | 时钟来源 | 已知局限 |
|---|---|---|---|---|
| first_packet_ms | 采集函数进入到首个 AVPacket 从容器 demux 出来 | t0→t1，`time.perf_counter()` | 客户端单调时钟 | 含 RTSP 握手 + **等待下一个关键帧**。源关键帧间隔 1.0s，此项实测可在 ~30ms 到 ~1000ms 间变化，不是网络 RTT |
| first_decode_ms | 采集函数进入到首个解码帧返回 | t0→t2 | 同上 | **不等于用户可见首帧**，显示侧未测量；受 GOP 相位支配 |
| frames_decoded | 采集窗口内解码出的帧数（v0.3 前口径，不含 flush） | 0→窗口结束 | 同上 | 带 B 帧源上系统性少 2 帧，已由 `frames_total` 取代 |
| **frames_total** | 解码帧 + 循环结束后 flush 出的残余帧 | 0→窗口结束 | 同上 | v0.3 起主口径，与 ffprobe 一致 |
| **frames_flushed** | 显式 flush 补出的帧数 | 循环结束后 | 同上 | 正常应为源 B 帧数（本项目为 2） |
| nominal_frames | 采集窗口 × 源流帧率(30) | — | 媒资元数据 | 作为"完全不丢"的理论上界 |
| delivery_ratio | frames_total / nominal_frames | — | 计算值 | **会被启动延迟稀释**，长首帧会压低交付率而并非丢帧，必须配合稳态 fps 读 |
| steady_fps | frames_total / (采集窗口 − 首帧延迟) | — | 计算值 | 用总时长倒推，含窗口截断误差 |
| **window_fps** | (帧数 − 1) / 窗口内首末帧间隔 | t2→t3 | 客户端单调时钟 | v0.3 起主口径，不受启动延迟与窗口截断影响 |
| **server_discard_frames** | MediaMTX 记录的 `reader is too slow` 累计丢帧 | 服务端日志 | 服务端自身 | 独立于 PyAV 的第三方观测；只证明"服务端丢了帧"，不证明用户看到卡顿 |

**明确不做的事**：不把任何一项叫 MOS 或 QoE 分数；不宣称代表用户主观感受；
不把 `first_decode_ms` 等同于 TTFB 或 TTFF（三者定义不同，本版本只测了解码首帧）。

**口径变更纪律**：`names / 事件定义 / flush 语义` 任一项改动都视为新口径。
新口径必须换新批次名并重跑基线，禁止与旧批次合并统计。旧批次在样本表中 `collector_version`
标为 `v0.2(legacy)` 并回退使用 `frames_decoded`。

### 6.1 标准指标覆盖矩阵（对外的诚实边界）

评审和 JD 用的词（TTFF / rebuffering_ratio / packet loss / 实际码率）与本仓库字段**不是一一对应**。
`reports/metric_coverage.md` 由代码生成，逐项写明「测了 / 没测 / 缺测原因 / 近似字段 / 计划」：

```powershell
python src/orchestrator/analyze.py --coverage --batch batch03_v03
```

当前矩阵（`--batch batch08_udp_seed`）：**已测 7 项、仅模型推算 2 项、未测 4 项**（共 13 项）。
跨项目批次 `batch06_cross` 与 TCP 批次（`batch03_v03` 等）都不会让覆盖结论倒退：
它们没有 UDP 丢包数据，矩阵会在「本批次的数据缺口」里点名 `relay_effective_loss_pct` 为空。四条关键结论先记住：

1. **TTFF 未测**。`first_decode_ms` 的终点是 `decode()` 返回帧，早于播放器渲染，
   只能在报告里写「首帧解码延迟」；写成 TTFF 就是偷换概念，要等 B4 独立播放器交叉验证。
2. **`rebuffering_ratio` / `stall_count` 只是模型值**。v0.4 起由 `player_model.py` 在
   「恒定 1x 播放 + 起播缓冲 1000ms」假设下推算，状态为 `MODEL_ONLY`：写进报告必须带「模型」二字，
   不得写成播放器实测。模型未包含解码前缓冲、渲染队列、vsync、A/V 同步与 ABR 切换，
   真实播放器只会更差。
3. **中继侧丢包已测，端到端丢包仍未测**。v0.6 起 `packet_loss_pct` 标为已测，
   字段是中继的 `relay_effective_loss_pct`（注入点实测丢弃/收到），只丢 RTP、均匀独立、无 burst；
   客户端侧不统计 RTP 序号，所以「客户端端到端丢包率」单列为 `e2e_packet_loss_pct` 仍未测。
   `avg_bitrate_kbps` / `jitter_actual_ms` 同样未测：代理侧字节计数不等于客户端实际收到字节，
   到达间隔抖动只有解码帧轨迹可代理，不等同于包级抖动。缺测理由写在矩阵里，不填 0、不估算。

`--coverage` 是只读派生动作，不会改写任何批次的 `summary.csv` / `samples.csv`；
若某字段标为已测、但批次数据全为空，矩阵会在「本批次的数据缺口」里点名，
用来抓「文档写了已测、数据里其实没有」的漂移。

### 6.2 播放器缓冲模型（MODEL_ONLY）

`src/orchestrator/player_model.py` 输入逐帧 `(arrival_ms, pts_s)`，输出 `startup_delay_ms`、
`stall_count`、`stall_total_ms`、`rebuffering_ratio`、`buffer_min_ms`。三条硬规则：

1. **模型就是模型**：结果状态恒为 `MODEL_ONLY`，`summary.md` 里单独成表，标题带 `(MODEL_ONLY)`；
   与实测指标混排会被测试拦住。
2. **窗口尾部必须显式传**：不传 `window_ms` 时只算到最后一帧到达，重度拥塞档会把"窗口结束仍缺水"
   漏算成不卡；`analyze.py` 已按采集窗口时长传入。
3. **不许单独用 `stall_count` 排序档位**：3.5Mbps 档 39.4 次（单次 32ms）、2Mbps 档 15.0 次（单次 134ms），
   次数少≠体验好。必须与 `rebuffering_ratio` / `stall_total_ms` / `window_fps` 同读。

---

## 7. 已知限制

1. **端到端丢包与 burst 丢包未实现**：v0.6 的中继只能在中继统计注入点丢包（均匀独立、只丢 RTP），
   客户端侧不收 RTP 序号，burst 丢包/reorder/丢包叠加抖动都没有做。见 `docs/FINDINGS_v0.6.md` 第 4 节。
2. **卡顿/重缓冲只有模型值，无实测**：`stall_count` / `rebuffering_ratio` 来自 `player_model.py`
   的缓冲水位模拟（`MODEL_ONLY`），不是播放器实测；要到实测至少需要独立播放器（libVLC/GStreamer）
   交叉验证。模型的已知偏乐观之处：丢帧导致的 PTS 跳跃会被当成"数据够"（见 `docs/FINDINGS_v0.4.md` 第 5 节）。
3. **无主观数据**：未做任何主观评分实验，也没有资格做。
4. **首帧时间口径无独立复核**：帧计数已用 ffprobe 独立验证（✅），但首帧时间仍只有自研采集器一处来源，
   需独立播放器交叉验证。
5. **首帧绝对值受 GOP 相位支配**：`--warmup` 与源关键帧间隔共同决定读数，跨口径不可比，详见
   `docs/VERIFICATION_v0.3.md` 第 3 节。
6. **无网络时间线证据**：抓包受 Windows 回环 + Npcap 阻塞，`delay_200` 的"4 次往返"仍是假设，
   不是已证实的归因。
7. **单机回环 / 单机虚拟链路**：服务端与客户端在同一台机器。v0.9 的 netem 链路走 netns + veth，
   虽然把限速搬到链路层，但仍是单机虚拟链路，没有真实链路特征，绝对时延数值不可外推到真实网络。
8. **时延施加粒度**：代理按 64KB 数据块施加延迟，不是按包，与 Linux netem 的按包延迟语义不同。
9. **跨项目对照内容单一**：v0.5 的码率对照只用了 1 条 KoNViD 序列，而 P1 契约是 6 条序列的均值，两侧样本量不对等。
10. **编码契约覆盖窄**：契约只到 1500 kbps，3000k 档没有契约点。选档表在这段留空并标 `OUT_OF_CONTRACT`，不外推、不插值——要覆盖就回 P1 扩契约，不能在本项目补推断值。
11. **delay 拐点只定位到区间、斜率只是等效解释**：netem 档位粒度 10 ms（含 10 ms jitter），v0.11 只能把拐点定位在 20~30 ms 之间；「斜率 1.815 ≈ 1.8 个串行下行往返」是等效解释，要证实需抓包数首帧前的请求-响应次数与 TLS RTT，本仓仍未做（同第 6 条）。

---

## 8. 复现实验的判据

别人拿到本仓库后，应当能独立完成并得到同向结论：

1. 按第 2 节装好依赖，跑通一次 `--profile normal --repeats 1`，`status=ok`；
2. 跑 `python tools/verify_decoder.py`，两条合成源的 v0.3 帧数与 ffprobe 偏差均为 0；
3. 按第 4.1 节用**同一个 `--warmup`** 跑 5 个档位各 5 次，25 次全部 `status=ok`；
4. 按 4.2 节生成 summary，应观察到与 `docs/FINDINGS_v0.2.md` 第 3 节一致的**方向性**规律：
   延迟类劣化推高首帧延迟、稳态帧率接近满帧；带宽类劣化压低稳态帧率、首帧延迟接近基线；
   且 rate_2000 档的 `server_discard_frames` 显著大于 0，normal 档为 0。
5. 首帧**绝对数值**不要求与历史批次一致（受 GOP 相位支配），只要求同批次内档间关系一致。
6. 跑 `python -m pytest -q`，96 条通过（素材缺失时帧计数那 2 条为 skip，不算通过）；
   并用 `--coverage` 刷新标准指标覆盖矩阵，确认「未测」项没有被悄悄改成估算值。
7. 跨项目打通：先在 P1 跑 `export-contract` 得到 `ladder_contract.json`，再跑 `select_rung.py --batch batch06_cross`。
   应看到 2Mbps + 3000k 档交付率显著低于其余三档（约 0.57 vs 0.94），且该档质量列在契约覆盖前必须为空。

若档间规律不一致，请先核对第 5 节档位定义与第 6 节口径是否一致，再核对媒资 SHA256 与 `--warmup`。
