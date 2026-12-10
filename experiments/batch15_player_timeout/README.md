# batch15：75 kbit 高档素材的播放器超时补测

## 为什么跑

batch14 的 75 kbit 复合档里，最高码率素材 `h264_3000k_9480678073.mp4` 10 次只成功 5 次，
失败 5 次 = 2 次 `page_timeout`（runner 150 s 上限）+ 3 次 `timeout_25s`。后者来自
`tools/render_probe/player.html` 里写死的播放器级超时：

```js
setTimeout(() => { if (!rec.done) {
  rec.error = rec.error || 'timeout_25s'; finish({ ok: false });
} }, 25000);
```

成功样本 TTFF 为 22.05~22.23 s，已经贴着 25 s，所以一半样本撞线。`runner.py --timeout`
放大的只是"等 result 文件"的时间，救不了这个页面内的硬超时。因此本批次先改代码再补测。

## 改了什么

| 文件 | 改动 |
| --- | --- |
| `tools/render_probe/player.html` | 新增 URL 参数 `ptimeout`（毫秒），默认仍 25000；超时错误名改为 `timeout_<秒>s`，历史批次的 `timeout_25s` 名字不变 |
| `tools/render_probe/runner.py` | `run_once` 新增 `player_timeout` 参数；CLI 新增 `--player-timeout`，非空时拼成 `&ptimeout=<ms>` |
| `tests/test_player_timeout.py` | 4 条用例钉住默认值 25000、CLI 参数存在、页面确实读 URL 而非再写死 |

默认路径完全不变，所以 batch11~14 的口径可以直接与本批次拼接。

## 怎么跑

- stage：`c75_long_9480`
- 素材：`h264_3000k_9480678073.mp4`，reps=10
- netem：`rate 75kbit delay 40ms 10ms loss 1%`（与 batch14 `c75_d40_l1` 同档）
- runner：`--kbps 0 --timeout 150 --player-timeout 90000 --port-start 19100`
- 远程脚本：`/home/ubuntu/StreamQoELab/temp/b15_run.sh`
- 时间：22:04:56 start → 22:12:32 all done

qdisc counters 确认档位真实生效：`delay 40ms 10ms loss 1% rate 75Kbit`，
本 stage 的 `veth-host` 发出 4230008 bytes / 3171 pkt / dropped 14（与 batch14 的
`c75_d40_l1` 五个素材合计 10376 pkt / dropped 70 分开计数）。

## 结果

10/10 全部成功，0 失败：

| rep | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| TTFF (ms) | 22259.4 | 25141.8 | 25780.3 | 22218.2 | 30295.4 | 22232.3 | 22221.3 | 32885.7 | 22224.6 | 22219.6 |

本 stage 自身 n=10：mean 24747.9 ms、P50 22245.8 ms、min 22218.2 ms、max 32885.7 ms。

合并 `c75_d40_l1` 的 5 次成功样本后 n=15：

| 统计量 | 值 (ms) |
| --- | --- |
| mean | 23872.2 |
| P50 | 22224.6 |
| P90 | 28489.4 |
| min / max | 22048.9 / 32885.7 |

## 结论

1. **v0.14 的 22.1 s 是短尾端，不是中心。** 6 次落在 22.2 s 主模式，另有 25.1 / 25.8 / 30.3 / 32.9 s
   四次长尾。均值从 22120.8 抬到 23872.2 ms，P90 到 28489.4 ms。
2. **原来的 3 次 `timeout_25s` 是真实 25 s 右删失，不是误报。** 放宽到 90 s 后这些样本确实测出
   25.1~32.9 s 的值，说明页面 25 s 硬超时截断了真实分布的长尾。
3. **75/100 kbit 带宽对的 B 反解在 P50 口径下仍稳。** 该素材 B(100/150) P50 = 201.5 KiB，
   B(75/100) P50 = 207.3 KiB，相对偏差 +2.9%（用均值口径是 +18.6%，被长尾带偏）。
4. 后续所有涉及 TTFF 可能超过 25 s 的档位都应显式传 `--player-timeout`，否则右删失会假装成
   "该档位 TTFF 稳定"。

## 收尾

- `netem_lab.sh down` 已执行，残留 netns 0、残留 `veth-host` 0
- CSV / counters / stdout / 10 个 raw JSON 已回传本目录 `raw/`
- 统计口径：`experiments/batch14_knee_b75/summary_compound.csv` 中该素材该档 `stages` 字段为
  `c75_d40_l1+c75_long_9480`
