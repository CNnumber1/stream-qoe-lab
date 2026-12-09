# 跨项目选档查表（P1 编码契约 × P2 网络实测）

- 批次：`experiments/batch08_udp_seed`（analyze.py 汇总）
- 契约：`MediaQualityLab v1.0`，来源 `D:\proj\7.实习项目\1.项目\1.MediaQualityLab\data\experiments\codec_rd_v1\codec_rd_points.csv`，sha256 `4bf7338c36777d94…`
- 匹配规则：源文件名里的目标码率必须精确等于契约里的 `target_bitrate_kbps`，档间不插值。
- 约束：由调用者显式给出；未给即 `not-required`，本表不做任何「合格」判定。

## 联合表

| 网络档位 | 源文件 | 源内容 | 源实测码率 kbps | 契约状态 | 契约 VMAF | 最差帧 VMAF | 交付率 | 稳态 fps | 首帧解码 ms | 服务端丢帧 | 重缓冲占比（MODEL_ONLY） |
|---|---|---|---|---|---|---|---|---|---|---|---|
| udp_direct_konvid3000 | `src_konvid_1080p30_3000k.mp4` | real | 3123.8 | OUT_OF_CONTRACT | — | — | 0.942 | 30.79 | 1650.7 | 0.0 | 0.000 |
| udp_loss0_konvid3000 | `src_konvid_1080p30_3000k.mp4` | real | 3123.8 | OUT_OF_CONTRACT | — | — | 0.942 | 30.79 | 1650.8 | 0.0 | 0.000 |
| udp_loss1_konvid3000 | `src_konvid_1080p30_3000k.mp4` | real | 3123.8 | OUT_OF_CONTRACT | — | — | 0.926 | 31.01 | 2080.1 | 0.0 | 0.000 |
| udp_loss3_konvid1500 | `src_konvid_1080p30_1500k.mp4` | real | 1554.3 | MATCHED | 96.20 | 84.35 | 0.893 | 29.82 | 2036.3 | 0.0 | 0.000 |
| udp_loss3_konvid3000 | `src_konvid_1080p30_3000k.mp4` | real | 3123.8 | OUT_OF_CONTRACT | — | — | 0.895 | 30.00 | 2100.6 | 0.0 | 0.000 |

## 约束与判定

生效约束：`min_delivery_ratio=0.9`，`max_rebuffering_ratio=0.05`

- `udp_direct_konvid3000` + `src_konvid_1080p30_3000k.mp4`：网络侧满足，但编码侧无契约点、质量不可判定
- `udp_loss0_konvid3000` + `src_konvid_1080p30_3000k.mp4`：网络侧满足，但编码侧无契约点、质量不可判定
- `udp_loss1_konvid3000` + `src_konvid_1080p30_3000k.mp4`：网络侧满足，但编码侧无契约点、质量不可判定
- `udp_loss3_konvid1500` + `src_konvid_1080p30_1500k.mp4`：不满足
- `udp_loss3_konvid3000` + `src_konvid_1080p30_3000k.mp4`：不满足

## 口径边界

- 契约覆盖的码率点仅 [300, 600, 1000, 1500] kbps，超出范围的源（如 3000k）标 `OUT_OF_CONTRACT`，不插值、不外推。
- 「源实测码率」来自 `media/manifest.json` 的容器实测值，不是目标码率。
- 交付率 = 采集到的总帧数 /（采集时长 × 30fps），非用户可见指标。
- 重缓冲占比与卡顿次数全部是播放器缓冲模型的推算值（MODEL_ONLY），不是播放器实测。
- 首帧解码时间包含「等下一个 IDR」的相位等待，档间比较需谨慎，绝对值不代表网络时延。
- 合成源（`src_1080p30_10s.mp4`）没有契约点：契约来自真实内容的 RD 实验。
