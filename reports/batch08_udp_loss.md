# batch08_udp_seed：RTSP over UDP 真实丢包对照（v0.6 B5）

本文件是对 `experiments/batch08_udp_seed/summary.md` 的结论归纳，数字全部来自该批次
`summary.csv` / `samples.csv` / `proxy_stats.json`，不含任何估算或外推。
复现命令见文末。

## 1. 为什么这个批次存在

v0.5 及以前所有档位都跑在 `rtsp_transport=tcp` 上，`netem_proxy.py` 是纯 TCP 字节流转发，
结构上无法丢 UDP 包，因此「丢包」在代码里是 `loss_supported=false`、在计划里是 `planned`。
v0.6 新增 `src/control/rtsp_udp_relay.py`（RTSP 应用层代理 + RTP/UDP 中继），
把 SETUP 里的 `client_port` 改写到中继端口，再按概率决定是否把 RTP 包转发给真实的
`server_port`，从而在应用层注入**真实丢包**（不是模型、不是配置声明）。

## 2. 批次结构（5 档 × 3 次，每次 20s）

| 档位 | 传输 | 配置丢包 | 用途 |
|---|---|---|---|
| `udp_direct_konvid3000` | UDP，不经中继 | 0 | UDP 直连基线（证明 UDP 通道本身不引入额外损伤） |
| `udp_loss0_konvid3000` | UDP，经中继 | 0% | 中继零丢包对照（隔离「中继本身」的开销） |
| `udp_loss1_konvid3000` | UDP，经中继 | 1% | 轻度丢包 |
| `udp_loss3_konvid3000` | UDP，经中继 | 3% | 中度丢包（3000k 源） |
| `udp_loss3_konvid1500` | UDP，经中继 | 3% | 同丢包率下换低码率源（1500k） |

源为 P1 同源 KoNViD 真实内容重采样 CBR：`src_konvid_1080p30_3000k.mp4`（实测 3123.8 kbps）
与 `src_konvid_1080p30_1500k.mp4`（实测 1554.3 kbps）。

## 3. 丢包是否真的发生（中继侧实测，非配置值）

| 档位 | RTP 到达包 | RTP 丢弃包 | 实测丢包率 | 配置丢包率 |
|---|---|---|---|---|
| `udp_direct_konvid3000` | —（无中继） | — | — | 0% |
| `udp_loss0_konvid3000` | 5869 | 0 | 0.000% | 0% |
| `udp_loss1_konvid3000` | 5864 | 55 | 0.938% | 1% |
| `udp_loss3_konvid3000` | 5888 | 170 | 2.881% | 3% |
| `udp_loss3_konvid1500` | 3106 | 96 | 3.080% | 3% |

实测值与配置值同量级且接近，说明注入真实生效；两者不完全相等是均匀独立丢包的正常抽样波动，
报告一律引用**实测值**，不得用配置值当证据。

## 4. 丢包对客户端解码轨迹的影响（真实缺帧，非模型）

| 档位 | 解码帧数 | 交付率 | PTS 断裂次数 | 缺失媒体时长 | 折合媒体时间占比 |
|---|---|---|---|---|---|
| `udp_direct_konvid3000` | 565.0 | 0.942 | 0.0 | 0 ms | 0.00% |
| `udp_loss0_konvid3000` | 565.0 | 0.942 | 0.0 | 0 ms | 0.00% |
| `udp_loss1_konvid3000` | 555.7 | 0.926 | 5.7 | 388.9 ms | 1.94% |
| `udp_loss3_konvid3000` | 537.0 | 0.895 | 19.0 | 1300.0 ms | 6.50% |
| `udp_loss3_konvid1500` | 535.7 | 0.893 | 21.0 | 1433.4 ms | 7.17% |

三条可写进结论的事实：

1. **丢包生效且可观测**：PTS 断裂次数随丢包率单调上升（0 → 5.7 → 19），
   缺失媒体时长从 0 涨到 1.3s / 1.43s。
2. **放大倍数约 2 倍**：3% 链路丢包对应 6.5%~7.2% 的媒体时间缺失。丢一个参考帧会带走其后
   若干帧，因此「丢包率 ≠ 缺帧率」，两者不能互换表述。
3. **没有观察到「低码率更抗丢包」**：同样 3% 丢包，1500k 源交付率 0.893、缺失媒体时长 1433ms，
   3000k 源为 0.895 / 1300ms——低码率源反而略差。差距本身很小、n 仅 3，
   **不足以断言码率与丢包敏感度存在系统关系**；可以确定的只有「损伤由丢包率主导」，
   不能反过来说「降低码率能抗丢包」。

## 5. 同一批次的服务端与模型侧证据（用于排除别的解释）

- `server_discard_frames` 全部为 0：MediaMTX 没有报 `reader is too slow`，
  说明缺帧不是服务端丢弃造成的，而是 UDP 路径真实丢包 + 客户端解不出来。
- `decode_errors` 全部为 0：客户端没有报解码错误，只是「少了解码帧」，
  这解释了为什么缺帧只能从 PTS 断裂看出来，而不是从错误日志看出来。
- 播放器缓冲模型（`MODEL_ONLY`）在全部 5 档都给出 0 卡顿、0 重缓冲：
  因为 1000ms 起播缓冲 + 恒定 1x 假设下，本批次的缺帧还不足以让缓冲水位见底。
  **这不是「丢包不影响播放体验」的证据**，只是说明该模型对本实验的缺帧量不敏感；
  真实卡顿需要播放器实测，仍未做。

## 6. 本批次不能证明什么

- 不能证明用户主观感受或 MOS：全部指标是链路/解码侧，没有主观打分。
- 不能证明真实卡顿与重缓冲：卡顿列仍是 `MODEL_ONLY`。
- 不能证明端到端丢包率：中继只能计数注入点丢包，客户端侧未统计 RTP 序号，链路尾部
  （内核缓冲溢出、UDP 校验失败）未单独计数。
- 不能外推为「均匀丢包」以外的场景：本实现是均匀独立丢包，无 burst、无乱序、无延迟抖动叠加；
  真实弱网常是 burst 丢包，本实验不代表那种情况。
- 不能用于生产 ABR 结论：档位固定、无在线自适应逻辑。

## 7. 首包/首帧时间在本批次不作为结论依据

抽样看到会话建立段在同档内极差可达约 420ms（`udp_loss1` 为 785~1204ms），
与丢包率没有稳定单调关系，且该批次运行期间机器同时在跑测试与分析任务，
客户端进程启动抖动混入了该段。因此：

- 本报告不比较档间首包/首帧延迟；
- 需要该指标时应在静置环境单独复跑（见第 8 节命令）。

（同期 `summary.md` 的「首帧延迟三段拆解」表保留原始值，供后续复跑比对。）

## 8. 复现命令

`--profile` 一次只接受一个档位，5 个档位要逐个跑（同一 `--batch`、同一 `--warmup`）：

```powershell
cd D:\proj\7.实习项目\1.项目\2.StreamQoELab
$profiles = "udp_direct_konvid3000","udp_loss0_konvid3000","udp_loss1_konvid3000","udp_loss3_konvid3000","udp_loss3_konvid1500"
foreach ($p in $profiles) {
  python src/orchestrator/run_experiment.py --profile $p --repeats 3 --seconds 20 --batch batch08_udp_seed
}
python src/orchestrator/analyze.py --batch batch08_udp_seed
python src/orchestrator/select_rung.py --batch batch08_udp_seed --contract ..\1.MediaQualityLab\data\experiments\codec_rd_v1\ladder_contract.json --min-delivery-ratio 0.9 --max-rebuffering-ratio 0.05
```

三次重复各自使用不同随机种子（基值 20261210 + 序号），保证既复现也得到 3 个独立样本；
种子逐次记录在 `metrics.json` 的 `config.relay_seed`。
