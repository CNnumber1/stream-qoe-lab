# FINDINGS v0.5（跨项目打通版 · 正式结论）

日期 2026-12-09 ｜ 采集器 `COLLECTOR_VERSION = v0.4`（采集逻辑未改）｜ 正式批次 `experiments/batch06_cross`

> v0.5 不改任何 v0.4 的采集口径。它做的是把 P1（MediaQualityLab）的编码契约接进本项目的选档查表，
> 并用真实内容素材跑通「同一内容、不同源码率 × 不同网络容量」的四格对照。

---

## 1. v0.5 相对 v0.4 改了什么

| 变更 | 位置 | 影响口径 |
|---|---|---|
| 档位可声明源媒体 `src`，未声明时回落默认合成源 | `run_experiment.py`（`source_media()`、`PROFILES`） | 旧 5 档行为与旧批次数字完全不变 |
| `metrics.json` / `index.csv` 记录 `source_media` | `media_fingerprint()`、`append_index()` | 新增字段，仅追加 |
| 新增 4 个跨项目档位 | `rate_{2000,3500}_konvid{1500,3000}` | 新增档位，不改旧档 |
| 真实内容素材两条 | `media/src_konvid_1080p30_1500k.mp4`、`..._3000k.mp4` | 同内容同分辨率同帧率，只有码率不同 |
| 选档查表脚本 | `src/orchestrator/select_rung.py` | 只读契约与实测，不发明阈值 |
| 测试 | `tests/test_select_rung.py`（7 条） | 关键口径固定，总数 35 → 42 |

素材来源：P1 的 KoNViD-1k 序列 `10008004183.mp4`（960x540、25fps、8s、约 2057 kbps），
统一重采样为 1920x1080 / 30fps / 10s，用 libx264 CBR 编成 1500k 与 3000k 两档，无音频，GOP 30。
容器实测码率：1500k 档 **1554.3 kbps**，3000k 档 **3123.8 kbps**，合成源 4059.1 kbps。
`media/manifest.json` 逐条记录内容类型（`real` / `synthetic`）、实测码率与 `has_b_frames`。

---

## 2. 主结果（batch06_cross，n=2/档，20s 采集，warmup 2.0s）

| 网络上限 | 源码率（目标/实测） | 交付率 | 窗口实测 fps | 服务端丢帧 | 首包 ms | 首帧解码 ms | 卡顿次数（模型） | 重缓冲 ms（模型） | 重缓冲占比（模型） |
|---|---|---|---|---|---|---|---|---|---|
| 2 Mbps | 1500k / 1554.3 | **0.942** | **30.74** | 0 | 829.2 | 1673.2 | 0.0 | 0.0 | 0.000 |
| 2 Mbps | 3000k / 3123.8 | **0.568** | **19.74** | 1392.5 | 1370.4 | 2867.2 | 34.0 | 1692.4 | 0.109 |
| 3.5 Mbps | 1500k / 1554.3 | 0.942 | 30.72 | 0 | 827.1 | 1654.2 | 0.0 | 0.0 | 0.000 |
| 3.5 Mbps | 3000k / 3123.8 | 0.942 | 30.76 | 0 | 825.6 | 1672.2 | 0.0 | 0.0 | 0.000 |

编码侧质量（来自 P1 契约 `ladder_contract.json`，libx264，6 条真实序列）：

| 目标码率 | 契约 VMAF 均值 | 最差帧 VMAF | 本批对应源 |
|---|---|---|---|
| 1500 kbps | 96.20 | 84.35 | 有（`MATCHED`） |
| 3000 kbps | — | — | 无（`OUT_OF_CONTRACT`，契约只覆盖 300/600/1000/1500） |

---

## 3. 这次打通证明了什么

### 3.1 卡顿的开关是「源码率 vs 网络容量」，不是网络档位本身

同一内容、同一网络（2 Mbps），源码率从 1554 kbps 提到 3124 kbps：

- 交付率 0.942 → 0.568，窗口 fps 30.74 → 19.74；
- 服务端丢帧 0 → 1392.5，首包 829 → 1370 ms，首帧 1673 → 2867 ms；
- 模型侧从「完全不卡」变成「34 次卡顿、重缓冲 1692 ms、占比 0.109」。

反过来，3.5 Mbps 下同样两档源码率都满速无卡顿。**所以不是「3000k 就坏」，是「3000k 在 2 Mbps 里坏」。**

### 3.2 3.5 Mbps 下加码率拿不到网络侧收益，也拿不到已测的质量收益

3.5 Mbps 下 1500k 与 3000k 的网络侧指标几乎相同（交付率同为 0.942，窗口 fps 30.72 vs 30.76）。
而质量侧 3000k 落在契约覆盖范围之外，本项目**没有**它的 VMAF 数字，不能声称「3000k 画质更好」。
要下这个判断，必须先把 P1 契约扩到 3000k 档，而不是在这里补一个推断值。

### 3.3 契约与实测能对上，但只在契约范围内

1500k 档是唯一同时具备两侧数字的档位：编码侧 VMAF 96.20 / 最差帧 84.35，网络侧交付率 0.942 / 0 卡顿。
3000k 档只具备网络侧数字。查表脚本对这类行输出 `OUT_OF_CONTRACT`，不插值、不外推，
在给了约束的情况下也不会把它报成「满足」。

---

## 4. 选档查表怎么用（约束由调用者给，脚本不内置阈值）

```powershell
python src/orchestrator/select_rung.py `
  --batch batch06_cross `
  --contract "D:\proj\7.实习项目\1.项目\1.MediaQualityLab\data\experiments\codec_rd_v1\ladder_contract.json"
```

不带约束时只出联合表、**不给选档结论**。需要结论就显式给约束，例如：

```powershell
python src/orchestrator/select_rung.py --batch batch06_cross --contract <同上> `
  --min-delivery-ratio 0.9 --max-rebuffering-ratio 0.05 `
  --out-prefix reports\selection_batch06_cross_constrained
```

用这组示例约束跑出来的判定：

- `rate_2000_konvid1500`：满足
- `rate_2000_konvid3000`：不满足（交付率 0.568、重缓冲占比 0.109）
- `rate_3500_konvid1500`：满足
- `rate_3500_konvid3000`：**网络侧满足，但编码侧无契约点、质量不可判定**

最后一条是这次打通最重要的输出：它防止把「网络跑得动」读成「这档更好」。

产物：`reports/selection_batch06_cross.md` / `.json`（无约束）、
`reports/selection_batch06_cross_constrained.md` / `.json`（示例约束）。

---

## 5. 现在能说 / 不能说

**能说**

- 同一真实内容下，2 Mbps 上限里把源码率从约 1.55 Mbps 提到约 3.12 Mbps，交付率从 0.942 掉到 0.568，
  窗口 fps 从 30.74 掉到 19.74，服务端观测到 1392.5 帧丢弃，模型侧出现 34 次卡顿。
- 3.5 Mbps 上限里这两档源码率都满速、无卡顿、服务端零丢帧。
- 1500k 档的编码质量有实测来源（VMAF 96.20 / 最差帧 84.35，6 条真实序列），不是估算。

**不能说**

- 不能说 3000k 画质更好：契约没覆盖这一档，本项目没有它的质量数字。
- 不能说交付率、卡顿次数、重缓冲占比是用户可见体验：交付率是采集口径，
  卡顿与重缓冲是播放器缓冲模型的推算值（`MODEL_ONLY`）。
- 不能说这些结论能推广到任意内容：目前只有 1 条 KoNViD 序列，n=2。
- 不能说首帧解码时间的档间差异是网络差异：它仍受 IDR 相位支配。

---

## 6. 已知限制（v0.5 新增部分）

1. **内容单一**：跨项目对照只用了 1 条 KoNViD 序列。P1 契约是 6 条序列的均值，两侧样本量不对等。
2. **契约覆盖窄**：只到 1500 kbps，3000k 及以上没有契约点，选档表在这段是空白而非外推值。
3. **n=2**：每格 2 次采样，只够看方向性差异（0.942 vs 0.568 属于量级差异，可信；30.72 vs 30.76 这类差异不可信）。
4. **契约点与源码率的关系是「精确匹配」**：靠文件名里的 `_1500k` 对齐，不做码率容差匹配。
5. **丢包仍未实现**：本次两档都是限速型拥塞（TCP 代理），不是随机丢包。

---

## 7. 复现

```powershell
# 1) P1 侧：导出编码契约（不重新编码，只聚合已有 RD 点）
cd D:\proj\7.实习项目\1.项目\1.MediaQualityLab
.\.venv\Scripts\python.exe -m media_quality_lab export-contract

# 2) P2 侧：跑四个跨项目档位
cd D:\proj\7.实习项目\1.项目\2.StreamQoELab
.\.venv\Scripts\python.exe src\orchestrator\run_experiment.py --profile rate_2000_konvid1500 --repeats 2 --seconds 20 --warmup 2.0 --batch batch06_cross
.\.venv\Scripts\python.exe src\orchestrator\run_experiment.py --profile rate_2000_konvid3000 --repeats 2 --seconds 20 --warmup 2.0 --batch batch06_cross
.\.venv\Scripts\python.exe src\orchestrator\run_experiment.py --profile rate_3500_konvid1500 --repeats 2 --seconds 20 --warmup 2.0 --batch batch06_cross
.\.venv\Scripts\python.exe src\orchestrator\run_experiment.py --profile rate_3500_konvid3000 --repeats 2 --seconds 20 --warmup 2.0 --batch batch06_cross

# 3) 聚合 + 覆盖矩阵 + 选档查表
.\.venv\Scripts\python.exe src\orchestrator\analyze.py --batch batch06_cross
.\.venv\Scripts\python.exe src\orchestrator\analyze.py --coverage --batch batch06_cross
.\.venv\Scripts\python.exe src\orchestrator\select_rung.py --batch batch06_cross --contract <P1 的 ladder_contract.json>
```

判据：`python -m pytest -q` 42 条全绿；四格实验 `status=ok`；
选档表里 3000k 行必须是 `OUT_OF_CONTRACT` 且质量列为空。
