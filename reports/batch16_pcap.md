# batch16 报告：client 侧抓包看首帧前网络关键路径

**批次**：`experiments/batch16_pcap/`｜**结论版本**：`docs/FINDINGS_v0.13.md`
**规模**：2 stage × 3 rep = 6 次运行，全部 `ok=True`；12 条 TCP 连接、808 个报文，`tcpdump` 0 dropped。
**一句话**：抓包把 v0.12 的「1.85 斜率 ≈ 几个往返」结掉了——一次请求-响应被单向 delay 加 **1×delay**，
新连接是 **2×delay**，所以 `K = slope/2` 撤回；另外 TTFF 不含页面加载，会低估用户首屏等待约 2 倍。

## 1. 配置

| 项 | d0 | d100 |
| --- | --- | --- |
| netem | 无（`noqueue`） | `delay 100ms 10ms` |
| 应用层限速 | `--kbps 100` | `--kbps 100` |
| 素材 | `h264_200k_8688311915.mp4` | 同 |
| reps / timeout | 3 / 60s | 3 / 60s |
| qdisc Sent | 0 | 142286 B / 159 pkt |

抓包点在 netns 内 `veth-ns`（netem 挂宿主 `veth-host` egress），看到的是 Chrome 侧到达时刻。

## 2. 连接结构

每次 rep 稳定 4 条连接：probe（只握手）、page（`player.html` 4372 B）、**media（mp4，35.9~39.6 KB）**、other（收尾）。
`media_per_rep = 1.0`，6/6 次成立 → **首帧前媒体侧只有一条串行 HTTP 事务**。

## 3. 延迟归因

| 量 | 0 ms | 100 ms | 增量 | 读法 |
| --- | --- | --- | --- | --- |
| page SYN → 首字节 | 10.6 | 199.4 | +188.8 | 2×delay（SYN/ACK + 响应） |
| page GET → 首字节 | 4.2 | 102.2 | +98.0 | 1×delay |
| media GET → 首字节 | 0.5 | 97.2 | +96.7 | 1×delay |
| media SYN → 首字节 | 378.3 | 742.0 | +363.6 | 含前置阶段 |

单位 ms，均值为 3 次。

## 4. t0 对齐分解

| 段（均值） | 0 ms | 100 ms | 增量 | 计入 TTFF |
| --- | --- | --- | --- | --- |
| nav → t0 | 393.3 | 676.3 | +283.0 | 否 |
| t0 → media 首字节 | +17.8 | +96.6 | +78.8 | 是 |
| t0 → media 传输结束 | 2868.0 | 3202.3 | +334.3 | 是 |
| **t0 → 首帧（TTFF）** | **2650.4** | **2783.4** | **+133.0** | — |

对齐校验：media 的 GET 落在 t0 −17 ms ~ +39 ms，与 `v.src` 在点击时设置一致，误差几十 ms。

## 5. 影响到的既有表述

| 位置 | 原表述 | 处理 |
| --- | --- | --- |
| `FINDINGS_v0.12.md` §1.2 | `K = slope/2 ≈ 0.93`，称「约 1 个串行往返」 | **撤回**，改为斜率仅为经验回归值 |
| `FINDINGS_v0.12.md` 局限 1 | 「没有抓包数据」 | 改为「已补，转见 v0.13」 |
| `FINDINGS_v0.12.md` 头部 | 「当前结论版本」 | 标注被 v0.13 部分修正 |
| `README.md` 顶部与 v0.12 条目 | 同一处往返换算 | 同步改写并指向 v0.13 |

## 6. 产物

`experiments/batch16_pcap/`：`README.md`、`analyze_pcap.py`、`summary_pcap.csv`（24 行逐连接）、
`alignment_t0.csv`（6 行逐 rep）、`raw/`（12 个原始文件：cap / cap.err / counters / csv / stdout）。
测试：`tests/test_batch16_pcap.py`（5 条）。全仓 `pytest -q` → 105 passed。
