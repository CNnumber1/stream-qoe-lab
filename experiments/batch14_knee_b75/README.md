# batch14：delay 拐点加密、长尾复测与 75 kbit 第三带宽档

本批次在 Ubuntu 22.04 虚拟机上用内核 `netem` 继续 v0.11 之后的三项补强，一批次串跑放在同一后台脚本里，
目的是把 v0.11 留下的三个空档各自补上：

| stage | 补的是什么空档 |
| --- | --- |
| `s_delay_25` | delay 拐点只定位到 20~30 ms 区间，补 25 ms 把三点序列补成 20/25/30 |
| `c100_d40_l1_long` | v0.11 在 100 kbit 档对该素材有 4 次 `page_timeout`，被记为 ≥30 s 右删失；本 stage 单独放宽超时复测，确认是真删失还是偶发 |
| `c75_d40_l1` | 复合档只有 100/150 kbit 两档，反解出的 B 只有一组；补 75 kbit 得到第二组独立带宽对做交叉校验 |

结果先说结论：第三项拿到了一组几乎完全一致的独立反解，同时暴露出 v0.11 的一处**判断错误**——那不是 ≥30 s 右删失。

## 1. 环境与链路

与 batch11~13 完全相同，只换了批次目录：

- VM：Ubuntu 22.04.5 LTS Server，内核 5.15.0-208-generic，4 vCPU
- 仓库：`/home/ubuntu/StreamQoELab`，venv `.venv`，Python 3.10.12
- 素材：`$REPO/temp/render_probe/media3`（5 个 h264 素材）
- 服务器：`server.py --kbps 0`（不在应用层限速，带宽限制全部交给内核 netem）
- 链路：Chrome 在 netns `qoe`(10.9.0.2) → veth → server 在宿主侧 10.9.0.1，netem 挂在 `veth-host` egress（下行）
- 远程脚本：`/home/ubuntu/StreamQoELab/temp/b14_run.sh`（本地同名文件为本批次实际运行版本）

## 2. 跑批表

| stage | 素材 | netem | reps | `--timeout` | port-start |
| --- | --- | --- | --- | --- | --- |
| `s_delay_25` | `h264_200k_8688311915.mp4` | `delay 25ms 10ms` | 10 | 60 | 18700 |
| `c100_d40_l1_long` | `h264_3000k_9480678073.mp4` | `rate 100kbit delay 40ms 10ms loss 1%` | 10 | 150 | 18800 |
| `c75_d40_l1` | 5 素材 | `rate 75kbit delay 40ms 10ms loss 1%` | 10 | 150 | 18900 |

共 70 次运行：`s_delay_25` 10 次 + `c100_d40_l1_long` 10 次 + `c75_d40_l1` 50 次。

## 3. qdisc counters 核对

| stage | qdisc 实际内容 | Sent / dropped |
| --- | --- | --- |
| `s_delay_25` | `delay 25ms 10ms` | `dropped 0` |
| `c100_d40_l1_long` | `delay 40ms 10ms loss 1% rate 100Kbit` | 2508 pkt, `dropped 11` |
| `c75_d40_l1` | `delay 40ms 10ms loss 1% rate 75Kbit` | 10376 pkt, `dropped 70` |

`counters_before.txt` 在 apply 之后、runner 之前抓，`counters_after.txt` 在 runner 之后抓，
确认三档的 delay / loss / rate 都真的挂在 `veth-host` 上，不是只写进了命令行。

## 4. 目录结构

```
batch14_knee_b75/
├── README.md                     # 本文件
├── summary_single.csv            # batch12+13+14 合并后单因素统计
├── summary_compound.csv          # batch12+13+14 合并后复合档统计
├── summary_fit.csv               # delay 拟合 + 两组带宽对 B 反解 + 交叉校验
└── raw/
    ├── s_delay_25.csv
    ├── c100_d40_l1_long.csv
    ├── c75_d40_l1.csv
    ├── *_counters_before.txt / *_counters_after.txt
    └── json/<stage>/raw_*.json   # 逐样本原始结果
```

`summary_*.csv` 由 `experiments/batch12_repeat/analyze.py` 三 raw 目录合并生成，
`summary_fit.csv` 由 `experiments/batch13_delay_fine/fit.py --dir experiments/batch14_knee_b75` 生成。

## 5. 复现命令

```bash
# 分析：三个批次合并
python experiments/batch12_repeat/analyze.py \
  --raw experiments/batch12_repeat/raw \
  --raw experiments/batch13_delay_fine/raw \
  --raw experiments/batch14_knee_b75/raw \
  --out experiments/batch14_knee_b75

# 派生量：delay 斜率 + B 反解 + 交叉校验
python experiments/batch13_delay_fine/fit.py --dir experiments/batch14_knee_b75
```

## 6. 结果摘要

### 6.1 delay 25 ms 落在噪声内

| delay | n | mean (ms) | Δmean | P95 | 重尾 |
| --- | --- | --- | --- | --- | --- |
| 0 ms | 10 | 2656.0 | — | 2692.7 | 0 |
| 20 ms | 40 | 2656.8 | +0.8 | 2713.0 | 0 |
| **25 ms** | **10** | **2650.6** | **−5.3** | **2670.1** | **0** |
| 30 ms | 10 | 2663.2 | +7.3 | 2688.3 | 0 |
| 40 ms | 10 | 2680.3 | +24.4 | 2717.3 | 0 |

25 ms 的均值比 20 ms 还低 5 ms，方向与"延迟越大 TTFF 越长"相反，量级也在 σ（13 ms）以内。
所以拐点仍然只能定位在 **25~30 ms 之间**，25 ms 这一档本身没有可分辨的劣化。

拟合随之更新：

| 拟合范围 | 斜率 (ms/ms) | 截距 (ms) | R² |
| --- | --- | --- | --- |
| 全档 0~100 ms | 1.548 | 2628.9 | 0.9254 |
| ≥25 ms | 1.858 | 2608.4 | 0.9839 |
| ≥30 ms | 1.815 | 2611.7 | 0.9804 |

把 25 ms 也纳入后斜率略升、R² 略升，但结论形态没变：**≥25 ms 段斜率约 1.8~1.9 ms/ms**，
即一个单向下行往返延迟几乎 1:1 地进 TTFF。

### 6.2 v0.11 的"≥30 s 右删失"判断是错的

v0.11 在 100 kbit 档记录该素材 4 次 `page_timeout`，当时按"TTFF > 30 s"记为右删失，B 只作下界。
本次把 `--timeout` 放宽到 150 s、该素材单独跑 10 次，结果 **10/10 全部成功**，TTFF：

```
16.71  16.57  16.56  16.56  16.57  20.32  16.55  16.55  16.57  16.56  (s)
```

中位数 16.56 s，只有 1 次 20.3 s 略高。也就是说：该素材在 100 kbit + 40 ms + 1% loss 下的真实 TTFF 约
**16.5 s**，从未接近 30 s。原 4 次 `page_timeout` 更像同一批连续跑多素材时的偶发失败（Chrome 实例与
profile 累积），而不是"TTFF 超长被阈值截断"。

后果很具体：v0.11 里该素材 100 kbit 档的均值 17194.7 ms（n=8）是**幸存者偏低值**的判断必须撤回，
合并到 n=18 后均值 17059.0 ms，P50 16563.8 ms——真实值比 v0.11 记录更接近 P50 一侧。

### 6.3 75 kbit 档：B 的第二种独立反解

75 kbit 档均值（n=10；`h264_3000k_9480678073` 只有 5 次完整，已并入 batch15 补测共 n=15，见 6.4）：

| 素材 | 75 kbit mean (ms) | 100 kbit mean | 150 kbit mean |
| --- | --- | --- | --- |
| `h264_200k_10132105415` | 4156.7 | 3158.0 | 1953.6 |
| `h264_600k_5010279097` | 7652.5 | 5763.5 | 4288.8 |
| `h264_1500k_5010279097` | 11295.2 | 8518.3 | 5848.9 |
| `h264_3000k_5010279097` | 14789.1 | 12151.6 | 7882.7 |
| `h264_3000k_9480678073` | 23872.2 (n=15) | 17059.0 | 11313.2 |

B 反解（`B = (t_slow − t_fast) / (1/r_slow − 1/r_fast)`）在 100/150 与 75/100 两组带宽对上：

| 素材 | B(100/150) mean | B(75/100) mean | 相对偏差 | B(100/150) P50 | B(75/100) P50 | 相对偏差 |
| --- | --- | --- | --- | --- | --- | --- |
| `h264_1500k_5010279097` | 97.8 KiB | 101.7 | +4.0% | 102.0 | 102.4 | **+0.4%** |
| `h264_200k_10132105415` | 44.1 | 36.6 | −17.0% | 34.6 | 34.2 | **−1.2%** |
| `h264_3000k_5010279097` | 156.3 | 96.6 | −38.2% | 134.6 | 135.0 | **+0.3%** |
| `h264_3000k_9480678073` | 210.4 | 249.5 | +18.6% | 201.5 | 207.3 | **+2.9%** |
| `h264_600k_5010279097` | 54.0 | 69.2 | +28.1% | 69.6 | 69.9 | **+0.4%** |

**用均值反解，两组带宽对最多差 38%；用中位数反解，最大只差 2.9%。**
差别全部来自单次长尾：例如 `h264_3000k_5010279097` 在 100 kbit 档有 17.77 s 的一次离群，
均值被抬高约 1 s，摊到 B 上就是 20 KiB 量级的误差。

这同时给了带宽-时间线性模型一个真正独立的检验：两组带宽对来自不同档位、不同批次、不同 netem 组合，
中位数口径下反解一致到 3% 以内，说明"首帧前传输的字节数 B 是一个与带宽档无关的常数"这个假设在
75~150 kbit 区间站得住。

### 6.4 75 kbit 高档素材撞上 25 s 播放器硬超时

`c75_d40_l1` 里 `h264_3000k_9480678073` 10 次只成功 5 次，失败 5 次：2 次 `page_timeout`（150 s 上限）、
3 次 `timeout_25s`。后者来自 `player.html` 里硬编码的播放器级超时：

```js
setTimeout(() => { if (!rec.done) { rec.error = 'timeout_25s'; finish({ ok: false }); } }, 25000);
```

成功样本 TTFF 约 22.05~22.23 s，已经贴着 25 s 线，所以一半样本撞线。这是**真正的 25 s 右删失**，
而且它来自页面固定值，`runner.py --timeout` 放宽也救不回来。为此给页面加了 URL 参数 `ptimeout`、
给 runner 加了 `--player-timeout`（默认仍 25000，历史批次口径不变），补测见
`experiments/batch15_player_timeout/`：放宽到 90 s 后该 10 次全部成功，真实 TTFF 为
22.2 s ×6 次主模式外带 25.1 / 25.8 / 30.3 / 32.9 s 长尾，合并 n=15 后 mean 23872.2 ms、P50 22224.6 ms。
换句话说 batch14 记录到的 22.1 s 是**短尾端**，不是该档的真实中心。

## 7. 收尾

- `netem_lab.sh down` 已执行，残留 netns 0、残留 `veth-host` 0
- 远程 `probe_out/b14` 已 `chown` 回 ubuntu，CSV / counters / raw JSON 已回传本目录
- 失败样本按删失记录，未从 CSV 删除
