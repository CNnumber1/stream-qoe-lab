# FINDINGS v0.15 — 把「端到端比 TTFF 高 0.38~0.40s」拆开：300.2ms 是硬编码、约 60ms 是 Chrome 导航准备、其余是页面加载

- **版本**：v0.15
- **日期**：2026-12-10
- **批次**：`experiments/batch18_navtiming`（63 次运行，全部 ok、0 失败）
- **上游版本**：`docs/FINDINGS_v0.14.md`（当前结论版本，本文件取代其「0.38~0.40s 未解释黑箱」的表述，其余结论不变）
- **测量环境**：Ubuntu 22.04.5 Server VM（内核 5.15.0-208）、内核 netem 挂 `veth-host` egress、Chrome 159 headless、服务端 `--kbps 0`
- **没有改动的口径**：v0.8 起的 32KiB 起播台阶、v0.9 的 B 反解公式、v0.12 的「复合档 B 用 P50」、v0.14 的 `e2e = nav_to_click_ms + ttff_render_ms` 定义本身

---

## 0. 一句话

v0.14 只能说「端到端比 TTFF 恒定高 0.38~0.40s，来源不明，且 `nav_to_click_ms` 降级为只能定标」。v0.15 把这段黑箱拆完了：其中 **300.2±0.1ms 是 `player.html` 硬编码的起播静默**、**≈60ms 是 Chrome 发起导航前的准备**、**≈15~20ms 是两帧 rAF 与调度间隙**；而 `nav_to_click_ms` 在 ≥20ms 延迟档上那条「几乎不随延迟变化的平台」是**假象**——它是页面加载时间上升与探针段偶发冲高相抵的结果，不是物理结论。

---

## 1. 探针段拆解：300ms 静默是硬编码，实测 300.2±0.1ms

v0.14 已确认 `nav_to_click_ms` 混着 `player.html` 的 `setTimeout(..., 300)`。本批给探针加了 rAF 打点（`raf1_ms` / `raf2_ms` / `raf_gap_ms` / `load_to_raf1_ms` / `raf2_to_t0_ms`），把 `load → t0` 之间彻底拆开。

`load_to_t0_ms` 的三个分量（`s_raf_d0` 与 `s_raf_d100`，各 6 次）：

| 分量 | d0 mean±sd | d100 mean±sd | 含义 |
|---|---|---|---|
| `load_to_raf1_ms` | 8.0±3.0 | 19.5±11.3 | `loadEventEnd` → 第一帧 rAF |
| `raf_gap_ms` | 16.3±12.0 | 5.4±2.6 | 两帧 rAF 之间（理论 1 帧 ≈16.7ms） |
| `raf2_to_t0_ms` | **300.2±0.1** | **300.2±0.1** | 第二帧 rAF → `t0`，即硬编码静默 |
| `load_to_t0_ms` | 324.6±11.4 | 325.1±11.7 | 合计 |

**`raf2_to_t0_ms` 在 12/12 次样本里都是 300.1~300.3ms**，方差 0.1ms，说明 `setTimeout(300)` 的投递精度极高、本身不构成抖动源。探针段稳定时的构成是：

```
probe_leg ≈ 300.2ms(硬编码) + 1.6~41ms(两帧 rAF) + 5~35ms(load→rAF 间隙) ≈ 306~376ms
```

这与 v0.14 记的「扣除后仍含 2 个 rAF（~33ms）与 Chrome 页面初始化」一致，只是现在两个量各自有了实测值，不再需要估。

---

## 2. `nav_to_click_ms` 的「平台」是假象：页面加载在涨、探针段在跌

v0.12~v0.14 反复遇到同一个怪现象：`nav_to_click_ms` 在 0→20ms 跳一次（≈478→594~644），之后 20~100ms 几乎不动（≥30ms 段斜率 0.180，R² 仅 0.29），v0.14 因此把它降级为「只能定标」。

本批用 delay 六点扫描（0/20/30/50/80/100ms × 6 次）直接看到了原因：

| delay | `page_load_ms` | `probe_leg_ms` | `nav_to_click_ms` |
|---|---|---|---|
| 0ms | 92.5 | 361.5 | 454.0 |
| 20ms | 130.4 | 510.0 | 640.4 |
| 30ms | 161.0 | 524.5 | 685.5 |
| 50ms | 212.9 | 471.8 | 684.6 |
| 80ms | 304.2 | 388.2 | 692.4 |
| 100ms | 371.2 | 344.8 | 716.0 |

- `page_load_ms`（真实页面加载）**单调上升**：92.5 → 371.2，涨 **278.7ms**；
- `probe_leg_ms`（探针段）同期**在跌**：510.0 → 344.8，跌 **165.2ms**；
- 两者相抵，`nav_to_click_ms` 从 20ms 起就像「饱和」在 640~716。

同一现象在旧探针（未拆 rAF 的 `s_nav_*` 档，15 次）里表现为偶发冲高：`load_to_t0_ms` 在 d0 出现 590.9、在 d20 出现 555.9/637.8/648.6/569.0——**同一档位、同一环境，探针段相差 220~325ms**。这不是延迟效应（d20 比 d0/d100 都高），而是 headless 下的 rAF/调度偶发停滞。

**结论**：`nav_to_click_ms` 既不能做延迟归因（v0.14 的判断成立），也不能用它的「平台」或「跳变」描述任何物理过程。本批的 `page_load_ms` 才是可变现的分量。

---

## 3. `page_load_ms` 是干净的：2.828 × delay + 80.1，R² = 0.966

对六点扫描做最小二乘（`analyze_nav.py`，n=36）：

| 指标 | 斜率（ms / ms 单向延迟） | 截距（ms） | R² |
|---|---|---|---|
| `net_load_ms` = up + down | **1.857** | 20.6 | **0.974** |
| `page_load_ms` | **2.828** | 80.1 | **0.966** |
| `up_ms`（`ttfb - requestStart`） | 1.017 | 4.5 | 0.950 |
| `down_ms`（`load - ttfb`） | 0.841 | 16.1 | 0.939 |
| `req_nav_ms`（`requestStart`） | 0.970 | 59.5 | 0.870 |
| `ttff_render_ms` | 1.654 | 2619.1 | 0.870 |
| `nav_to_click_ms` | 1.943 | 554.8 | **0.394** |
| `e2e_ms` | 3.597 | 3173.9 | 0.717 |

三点值得单独说：

1. **`nav_to_click_ms` 的 R² 只有 0.394，而 `page_load_ms` 是 0.966**。同一个页面加载过程，两者相差 0.57——差值全部来自探针段的偶发抖动。这是「用哪个量做延迟归因」的量化依据，不是审美偏好。
2. **`up_ms` 斜率 1.017、R² 0.950**，即「请求发出 → 首字节」在已有连接上就是 **1×单向延迟**，逐档实测 3.2 / 25.5 / 35.2 / 56.4 / 85.4 / 105.7ms，线性度极高。这是 v0.13 抓包结论（1×delay）在浏览器 Navigation Timing 上的独立复现。
3. **`net_load_ms` 斜率 1.857 ≈ 2×delay，R² 0.974**，即「请求上行 + HTML 下行」合计 ≈ 2×单向延迟。这正是 v0.13 用抓包得到的「新连接 SYN→首字节 = 2×delay」，现在在页面级、不依赖抓包、六点拟合下再次成立。

---

## 4. `requestStart` 随延迟增长 0.970×delay：一个尚未定性的 Chrome 侧项

`page_load_ms` 拆成三段后，出现一个 v0.14 完全不知道的分量：

```
page_load_ms = requestStart + (ttfb - requestStart) + (load - ttfb)
             = req         + up                    + down
```

`req`（`requestStart`，Chrome 从导航开始到即将发出文档请求）在六档上为 65.3 / 75.0 / 87.8 / 105.5 / 134.1 / 161.4ms，斜率 **0.970×delay**、R² 0.870。

按 Navigation Timing 规范，`requestStart` 之前不含网络传输（DNS/TCP 建立发生在 `domainLookupStart`~`connectEnd`，且它们在 `requestStart` 之前）。因此这个 1×delay 的响应**不能直接解释为链路耗时**，但它在 d0→d100 上稳定增长约 96ms，且 R² 不低。

本批的处理方式：**不宣称机制**，只做口径隔离——把 `req` 从可归因链路的量里剔除，得到 `net_load_ms`。这也意味着 `page_load_ms` 的 2.828 斜率里，只有 1.857 可以归因链路，剩下 0.970 是挂着「Chrome 侧、随延迟增长、机制未定」标签的待查项。

---

## 5. v0.14 的「0.38~0.40s」现在的构成

v0.14 的结论是「端到端比 TTFF 恒定高 0.38~0.40s（扣 300ms 静默后）」。按本批实测，这段固定偏移可以逐项对上：

| 项 | 实测 | 证据 |
|---|---|---|
| `player.html` 硬编码起播静默 | **300.2ms** | `raf2_to_t0_ms` 12/12，sd 0.1ms |
| Chrome 发起导航前的准备 | **≈60ms** | `requestStart` 截距 59.5ms（d0 实测 65.3ms） |
| 两帧 rAF + 调度间隙 | **≈15~25ms** | `load_to_raf1_ms` + `raf_gap_ms` |
| 合计 | **≈380ms** | 与 v0.14 的 382ms 截距差、400.8ms 单档实测一致 |

也就是说，v0.14 里那个「说不清来源」的 0.4s 并不是页面渲染真的慢，而是 **300ms 自己的探针静默 + 60ms 浏览器导航开销 + 20ms 帧调度**。真正属于「页面加载」的部分在 d0 只有 92.5ms（其中可归因链路 27.3ms）。

---

## 6. 对外口径更新

**应当这样引用：**

- 延迟对端到端的影响 = `ttff_render_ms`（1.654×delay）+ `net_load_ms`（1.857×delay）≈ **3.5×delay**；固定开销 ≈ 2.64s（TTFF 截距 2619 + 页面加载截距 21）。
- 报告端到端首屏时，**必须分开列**「探针固定开销 300.2ms（非用户成本）」「页面加载」「媒体起播 TTFF」三段，不能只给一个合计数。
- 延迟归因用 `net_load_ms`；`page_load_ms` 可作整体但需注明含未定性的 `requestStart` 项。

**不应再说：**

- 不说 `nav_to_click_ms` 在 >=30ms 段「斜率 0.18、已饱和」——那是两个反向趋势相抵的假象（§2）。
- 不把 0.38~0.40s 说成「页面渲染成本」——其中 300.2ms 是探针自带的（§5）。
- 不说 `requestStart` 的 1×delay 响应是 TCP 握手或任何具体网络机制（§4，机制未定）。
- 仍**不宣称**真实用户首屏、显示器出光、线上 ABR 或真实卡顿；本仓库所有端到端数字都是「容器内无头 Chrome 的呈现时刻 + 探针可定义的前置段」。

---

## 7. 本批的边界与未竟项

1. **delay 扫描强度只有 6 次/档**（batch12~14 是 10~40 次）。`page_load_ms` 的 2.828 斜率依赖 `req` 项，若 `req` 在更大样本下不稳，斜率会动。**待补**：`page_load_ms` 六点各补到 12 次。
2. **探针段冲高的根因未定位**。观测事实是：旧写法（`requestAnimationFrame(() => requestAnimationFrame(...))` 单行嵌套）15 次里 5 次冲高 220~325ms；拆开写法 12 次全部正常。样本量不足以断定是代码结构、还是当时 VM 负载所致，**只能定为「探针段存在偶发 +200ms 级抖动，用 `nav_to_click_ms` 报数会带上它」**。
3. **`requestStart` 的 0.970×delay 未定性**。已排除的替代解释：不是 DNS（输入是 IP、`redirectCount=0`、`nextHopProtocol=http/1.1`）、不是 TLS（明文 HTTP）。**未排除**：Chrome 内部把连接建立计入 `requestStart` 的平台实现差异、服务端 accept 前的排队、netns/veth 上 qdisc 对连接建立阶段的额外排队。
4. **只测了一个素材、一档带宽**（`h264_200k_8688311915` / 100kbit），与 batch12~14 单因素档一致，但不足以说明结论对全部素材成立。
5. **批次间存在 ±20~30ms 漂移**：同是 d100，本批 `nav_to_click_ms` 716.0，batch12~14 是 700.8；`ttff_render_ms` 本批 2787.7，v0.9 是 2790 附近。跨批比较请只比斜率、不比绝对值。

---

## 8. 复现

```bash
# Linux VM，root
cd /home/ubuntu/StreamQoELab
sudo tools/render_probe/netem_lab.sh up
# 六点 delay 扫描（batch18c）
bash /home/ubuntu/b18c_run.sh
# 回传 temp/probe_out/b18*/ 下 raw_*.json 到 experiments/batch18_navtiming/raw/
python experiments/batch18_navtiming/analyze_nav.py
```

`analyze_nav.py` 输出 `nav_breakdown.csv`（63 条逐样本）与 `summary.csv`（每档 mean/sd/P50/P90 × 9 个指标），并打印 §3 表格里的全部拟合系数。
