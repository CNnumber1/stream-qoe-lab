# batch16：client 侧抓包，定位「首帧前网络关键路径」

v0.12 留的局限第 1 条是「没有抓包」：delay 斜率 1.85 ms/ms 该换算成几个串行往返，一直靠推理。
本批次在 Chrome 所在 netns 里用 `tcpdump` 抓实际报文，把「首帧前发生了几次请求-响应、
每次被链路延迟加了多少」量出来。

**一句话结论**：抓包否掉了「斜率 ÷ 2 = 串行往返数」这个换算——单向 delay 对一次「请求 → 首字节」
的贡献是 **1×delay**，不是 2×；首帧前也确实只有 **1 条 media 串行事务**。1.85 只能当经验斜率用。

## 1. 环境与链路

| 项 | 值 |
| --- | --- |
| VM | Ubuntu 22.04.5 LTS Server，内核 5.15.0-208-generic，4 vCPU |
| 仓库 | `/home/ubuntu/StreamQoELab`，venv `.venv`，Python 3.10.12 |
| 素材 | `h264_200k_8688311915.mp4`（205630 B，`first_kf_bytes` 2910） |
| 服务器 | `server.py --kbps 100`（应用层限速 12.5 KB/s，不叠加 netem rate） |
| 链路 | Chrome 在 netns `qoe`(10.9.0.2) → veth → server 在宿主(10.9.0.1)，netem 挂 `veth-host` egress（只整形下行） |
| 抓包点 | netns 内 `veth-ns`，`tcpdump -n -tt -l -s 96 'tcp and host 10.9.0.1 and portrange 18700-18709'` |
| 远程脚本 | `/home/ubuntu/b16_run.sh`（本地 `temp/b16_run.sh` 为实际运行版本） |

抓包点选在 netns 侧的 `veth-ns` 而不是宿主 `veth-host`，是因为 netem 挂在 `veth-host` egress，
在 netns 侧看到的时刻已经包含了下行延迟，等价于 Chrome 侧观测到的到达时刻。

## 2. 跑批表

| stage | netem | reps | `--timeout` | port-start |
| --- | --- | --- | --- | --- |
| `s_cap_d0` | 无（`noqueue`） | 3 | 60 | 18701 |
| `s_cap_d100` | `delay 100ms 10ms` | 3 | 60 | 18701 |

共 6 次运行，全部 `ok=True`，无重试。

## 3. qdisc 与抓包健康度

| stage | qdisc（after） | Sent | tcpdump 统计 |
| --- | --- | --- | --- |
| `s_cap_d0` | `qdisc noqueue` | 0 B / 0 pkt | 481 captured / **0 dropped** |
| `s_cap_d100` | `qdisc netem 8002: ... delay 100ms 10ms` | 142286 B / 159 pkt | 327 captured / **0 dropped** |

两档 `0 packets dropped by kernel`，抓包本身没有丢样本。

## 4. 逐连接时序（`summary_pcap.csv`）

每次 rep 稳定出现 4 条 TCP 连接，`media_per_rep = 1.0`：

| role | 判定 | 每次 rep 条数 | 典型字节量 |
| --- | --- | --- | --- |
| `probe` | 只有握手、零字节 | 1 | 0 |
| `page` | `player.html` 响应 | 1 | up 919 / down 4372 |
| `media` | mp4 响应流 | **1** | up 391 / down 35.9~39.6 KB |
| `other` | 收尾小请求 | 1 | up 1177 / down 120 |

`media` 每次 rep 只有 **1 条**，即首帧前媒体侧是**单条串行 HTTP 事务**：没有并行分片、
没有多段 `Range` 串行请求。这直接否掉了「多段串行 Range 请求导致多次往返」的猜想。

关键量（相对该连接 SYN，单位 ms）：

| 量 | `s_cap_d0` | `s_cap_d100` | 增量 |
| --- | --- | --- | --- |
| `page` 的 SYN → 首字节 | 10.6（6.4/7.7/17.6） | 199.4（196.4/201.9/200.0） | **+188.8 ≈ 2×delay** |
| `page` 的 GET → 首字节 | 4.2（4.7/3.8/4.1） | 102.2（98.8/101.6/106.1） | **+98.0 ≈ 1×delay** |
| `media` 的 GET → 首字节 | 0.5（0.6/0.5/0.4） | 97.2（99.4/99.0/93.1） | **+96.7 ≈ 1×delay** |
| `media` 的 SYN → 首字节 | 378.3 | 742.0 | +363.6 |

拆开看很清楚：

- **一条新连接从 SYN 到拿到首字节，被加了 2×delay**（SYN/ACK 一段 + 响应首字节一段，两段都是下行）；
- **已经建好的连接上再做一次请求，只被加 1×delay**（只有响应首字节那一段）；
- 所以「单向 delay 的等效往返倍数」取决于数到哪一层，`slope / 2` 没有普遍依据。

## 5. 对齐到播放器 t0 的分解（`alignment_t0.csv`）

`t0` 是播放器里「点击等价时刻」（`marks.t0`），`ttff_render_ms = now() - t0`，
即 TTFF **不含页面导航**。对齐方式：同 rep 内 client 侧最早的 SYN 视为导航开始，
`t0_abs = nav_syn + nav_to_click`。校验点：`media` 的 GET 落在 t0 前 17 ms ~ 后 39 ms，
与 `v.src = src` 在点击时设置一致，说明对齐误差在几十 ms 量级。

| netem | rep | nav→t0 (ms) | TTFF (ms) | media GET 相对 t0 | media 首字节相对 t0 | media 传输结束相对 t0 |
| --- | --- | --- | --- | --- | --- | --- |
| `s_cap_d0` | 1 | 385.1 | 2616.7 | −16.8 | −16.3 | 2784.0 |
| `s_cap_d0` | 2 | 394.1 | 2661.6 | +29.6 | +30.1 | 2930.4 |
| `s_cap_d0` | 3 | 400.8 | 2673.0 | +39.1 | +39.5 | 2889.7 |
| `s_cap_d100` | 1 | 691.3 | 2732.4 | −15.3 | +84.1 | 3202.6 |
| `s_cap_d100` | 2 | 675.9 | 2833.6 | +0.1 | +99.1 | 3195.3 |
| `s_cap_d100` | 3 | 661.7 | 2784.2 | +13.4 | +106.5 | 3209.1 |

均值口径的分解（`s_cap_d0` → `s_cap_d100`）：

| 段 | 0 ms | 100 ms | 增量 | 是否计入 TTFF |
| --- | --- | --- | --- | --- |
| 导航 → t0（页面加载完并可点击） | 393.3 | 676.3 | **+283.0** | **不计入** |
| t0 → media 首字节 | +17.8 | +96.6 | **+78.8** | 计入 |
| t0 → media 传输结束 | 2868.0 | 3202.3 | +334.3 | 计入（TTFF 落在其前） |
| **t0 → 首帧（TTFF 本体）** | **2650.4** | **2783.4** | **+133.0** | — |

由此得到两条以前没写过的结论：

1. **TTFF 的 133 ms 增量里，约 79 ms 是 media 首字节相对 t0 的推后（正好 1 段），
   剩下约 54 ms 来自「起播所需字节」这段传输本身被拉长**，不是「多了几个往返」。
2. **页面加载吃掉的 283 ms 完全不在 TTFF 里**。100 ms 下行 delay 下用户从导航到能点播放
   多等 283 ms（2 段），再叠加 TTFF 的 133 ms。只说 TTFF 会低估用户的真实首屏等待。

## 6. 对 v0.12 斜率口径的修正

`docs/FINDINGS_v0.12.md` 曾写入：

```
等效串行往返数 K = slope / 2 = 1.85 / 2 ≈ 0.93   ← 撤回
```

撤回理由（都是本批次的实测结果）：

- 单向 delay 对一次「请求 → 首字节」的贡献是 **1×delay**（+96.7 ms @ 100 ms），不是 2×，
  所以「除以 2 得到往返数」这个换算没有前提；
- 首帧前媒体侧只有 1 条串行事务，但**页面阶段另有 2 段**同样受 delay 影响，串行段总数不是 1；
- TTFF 的增量（+133.0 ms）小于 media 首字节的推后（+363.6 ms，相对 SYN），
  说明有与网络重叠的开销在吸收延迟，不能把斜率反推成网络层往返次数。

修正后的写法：

> 1.85 ms/ms 是 30~100 ms 区间的**经验回归斜率**，含义仅为「该区间内每多 1 ms 单向下行延迟，
> TTFF 期望增加约 1.85 ms」。它既不是 RTT 数，也不能用于推断链路往返结构。
> 100 ms 单档实测增量 133.0 ms（1.33 ms/ms），与回归斜率并不相等，说明斜率并非常数。

## 7. 复现

```bash
# VM 内，先把仓库和 netem_lab.sh 就位
sudo tools/render_probe/netem_lab.sh up
echo 123456 | sudo -S nohup bash /home/ubuntu/b16_run.sh    # 两档 × 3 rep，含 tcpdump
# 回传后本地解析
.venv/Scripts/python.exe experiments/batch16_pcap/analyze_pcap.py \
    --align-out experiments/batch16_pcap/alignment_t0.csv
```

## 8. 局限

1. **只有 2 档 × 3 rep × 1 素材。** `get_to_first_byte` 的 1×delay 结论由 3 次一致观测支持
   （0.4~0.6 vs 93.1~99.4），但区间宽度（`delay 100ms 10ms` 的抖动）只有 3 个样本。
2. **t0 对齐是近似。** `nav_to_click` 来自 `performance.now()`，与抓包时钟不同源；
   用「同 rep 最早 SYN」代替 navigationStart，可能有 Chrome 预连接更早发出，误差几十 ms。
   第 5 节的分解只用于判断量级与时序方向，不做逐毫秒归因。
3. **抓包快照截断到 96 B。** 只看 TCP 头与长度，不解析 HTTP 语义，因此「1 条 media 事务」
   是按连接+字节量判定的，未校验请求头内容与 `Range` 字段。
4. **只整形下行。** 上行未整形，`other` 连接（up 1177 B）的上行耗时在两档都 <2 ms，
   真实不对称链路未覆盖。
5. **未覆盖 TLS。** 全链路 HTTP 明文，TLS 握手额外 1~2 个 RTT 的情况没有测。
