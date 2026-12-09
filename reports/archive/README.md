---
AIGC:
    Label: "1"
    ContentProducer: 001191440300708461136T1XGW3
    ProduceID: 7249ec200c72cba86f68a2e1e936d726_b08ce45ff3c711f191b5525400cd780f
    ReservedCode1: QHvcE12/HGszdtrgbhSYO+wPjqp8qCHRvDsW2SlvQgaBESKJZ2kJYUFmmAxGQvkHI0pWiu+r/Js+4NZ6DfjB64FF5G8uAUqdMO4N5nZBwvlEi9SI9+3B+zHc7CqWhKgQ+nGBnXfsNfg+tyI4bHU4SKPbvGMD74pPnU3POpHqM3trkxUMIW/0YIoFd+s=
    ContentPropagator: 001191440300708461136T1XGW3
    PropagateID: 7249ec200c72cba86f68a2e1e936d726_b08ce45ff3c711f191b5525400cd780f
    ReservedCode2: QHvcE12/HGszdtrgbhSYO+wPjqp8qCHRvDsW2SlvQgaBESKJZ2kJYUFmmAxGQvkHI0pWiu+r/Js+4NZ6DfjB64FF5G8uAUqdMO4N5nZBwvlEi9SI9+3B+zHc7CqWhKgQ+nGBnXfsNfg+tyI4bHU4SKPbvGMD74pPnU3POpHqM3trkxUMIW/0YIoFd+s=
---

# 根目录临时输出归档（2026-12-09）

这里存放原先散落在仓库根目录的 6 个 `.txt`。它们不是新的实验数据，
而是 `analyze.py` / `run_experiment.py` **终端打印结果的复制粘贴**，
写入时没有落盘路径，所以长期躺在根目录，容易被误认为唯一数据源。

## 文件与出处

| 文件 | 内容 | 权威数据在哪 |
|---|---|---|
| `an1.txt` | `phase_probe` 批次对照结果（6 次有效实验，normal 档，首帧三段拆解） | `experiments/phase_probe/summary.csv` / `summary.md` |
| `an2.txt` | `batch02_20261208` 批次对照结果（25 次，5 档） | `experiments/batch02_20261208/summary.csv` / `summary.md` |
| `phase_n.txt` | `phase_probe` 逐次实验的单行结果（首包/首帧/帧数/window_fps/服务端丢帧） | 各 `experiments/phase_probe/exp_*/metrics.json` |
| `smoke_b.txt` | `smoke_v03b` 冒烟批次终端输出片段 | `experiments/smoke_v03b/` |
| `smoke_c.txt` | `smoke_v03b` 第二次冒烟输出片段 | `experiments/smoke_v03b/` |
| `smoke_out.txt` | `smoke_v03` 单次冒烟输出 + index 路径 | `experiments/smoke_v03/index.csv` |

## 处置说明

- **没有删除**：这些文件包含当时的终端上下文（例如 `ready=log_event` 标识），
  对复盘"v0.3 改造前后口径差异"仍有参考价值，属于「失败与过程证据不删」原则的覆盖范围。
- **降级为副本**：其中出现的任何数字，若与 `experiments/<batch>/summary.csv` 不一致，
  一律以批次目录内的 CSV/JSON 为准——那是脚本直接落盘的产物，这些 txt 是人工复制。
- 后续同类输出请直接 `python src/orchestrator/analyze.py --batch <batch> | Tee-Object experiments/<batch>/summary_console.txt`，
  不要再写到仓库根目录。
*（内容由AI生成，仅供参考）*
