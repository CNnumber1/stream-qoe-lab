# batch18 — nav-timing 拆解（v0.15 / v0.15.1 复核）

目的：把 v0.14 里「端到端比 TTFF 高 0.38~0.40s，来源不明」这段拆成可命名项，并判定
`nav_to_click_ms` 到底能不能用来做延迟归因。

## 三个子批次

| 子批次 | 目录前缀 | 探针版本 | 档位 | 次/档 | 说明 |
|---|---|---|---|---|---|
| b18 | `s_nav_*` | v1（无 rAF 打点） | 0 / 20 / 100ms | 5 | 先验证 Navigation Timing 分量能否取到；顺带暴露探针段抖动 |
| b18b | `s_raf_*` | v2（加 rAF 打点） | 0 / 100ms | 6 | 验证 300ms 静默的实际投递精度与 rAF 间隔 |
| b18c | `s_ld_*` | v2 | 0/20/30/50/80/100ms | 6 | 主曲线：页面加载及其三段分解随延迟的变化 |
| b18d | `s_l12_*` | v2 | 0/20/30/50/80/100ms | 12 | 复核批次：补 §7.1 的样本强度，六点各 12 次 |

合计 135 次运行（b18a/b/c 63 + b18d 72），全部 `ok=True`，0 失败，无 `page_timeout`。

## 素材与链路

- 素材：`h264_200k_8688311915.mp4`（与 batch12~14 单因素档一致）
- 带宽：服务端 `--kbps 100`（应用层限速，与 batch12~14 同口径）
- 延迟：内核 netem 挂 `veth-host` egress，`--delay "<d>ms 10ms"`
- Chrome 在 `qoe` netns（10.9.0.2）→ veth → server（10.9.0.1）
- 端口起点 18701 / 18710 / 18720，避免与历史批次端口冲突

## 新增探针字段（`tools/render_probe/player.html`）

`rec.derived` 新增：

| 字段 | 含义 |
|---|---|
| `page_ttfb_ms` | `responseStart`，相对于 `navigationStart` |
| `page_dcl_ms` / `page_load_ms` | `domContentLoadedEventEnd` / `loadEventEnd` |
| `dcl_to_t0_ms` / `load_to_t0_ms` | DCL/load 到 `t0` 的间隔 |
| `page_nav` | Navigation Timing 原始子集（`requestStart` / `responseStart` / `domInteractive` / `nextHopProtocol` 等） |
| `raf1_ms` / `raf2_ms` | 两个 rAF 回调的实际时刻 |
| `raf_gap_ms` | 两帧 rAF 间隔 |
| `load_to_raf1_ms` | `loadEventEnd` → 第一帧 rAF |
| `raf2_to_t0_ms` | 第二帧 rAF → `t0`（即硬编码静默实测值） |

`setTimeout(..., 300)` 保留在 `raf2` 之后，`tests/test_batch18_nav.py` 钉死：
`raf2_to_t0_ms` 在容差内必须等于 300，避免有人改常量而没同步口径。

## 文件

```
analyze_nav.py          # 分析脚本：读 raw/*.json，出 nav_breakdown.csv + summary.csv + 打印拟合
nav_breakdown.csv       # 135 条逐样本，含 req/up/down/net_load 分解
summary.csv             # 17 档 × 9 指标 × (mean, sd, P50, P90)
raw/                    # Linux VM 回传的 raw_*.json（逐样本原始记录）与 runner 的 *.csv
README.md               # 本文件
```

## 运行

```bash
# Linux VM（root）
cd /home/ubuntu/StreamQoELab
sudo tools/render_probe/netem_lab.sh up
bash /home/ubuntu/b18c_run.sh          # 六点扫描（6 次/档）
bash /home/ubuntu/b18d_run.sh          # 复核批次（12 次/档，需 sudo）
# 回传 temp/probe_out/b18c/s_ld_*/{raw_*.json,*.csv} 到本目录 raw/
# 回传 temp/probe_out/b18d/s_l12_*/{raw_*.json,*.csv} 到本目录 raw/，命名 <stage>__<file>
python experiments/batch18_navtiming/analyze_nav.py
```

## 结论

见 `docs/FINDINGS_v0.15.md`。三条主结论（括号内为 n=72 复核值）：

1. `raf2_to_t0_ms` 标称 300ms，71/72 落在 300.1~300.5ms（1 条 310.7ms），与 delay 无关
   （斜率 -0.003）——硬编码静默、非用户成本，但不再宣称零抖动。
2. `nav_to_click_ms` 在 >=30ms 的「平台」是 `page_load_ms` 上升与 `probe_leg_ms` 下降相抵的
   假象：>=30ms 段 page_load 斜率 2.895（R² 0.973）vs probe_leg -2.396（R² 0.938），
   nav_to_click 只剩 0.499；全段 R² 0.491（batch18c 为 0.394）。
3. `net_load_ms = up + down` 斜率 1.820×delay（batch18c 1.857）、R² 0.973，复现 v0.13 的「2×delay」。

复核批次的完整对照见 `docs/FINDINGS_v0.15.md` §8。
