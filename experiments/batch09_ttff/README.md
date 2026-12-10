# batch09_ttff — 渲染侧首帧基线

P2 第一次把「用户侧起播」从 `MODEL_ONLY` 推到 `MEASURED` 的批次。
测量对象是首帧进入呈现管线的时刻，测量环境是**容器化无头客户端**（本地版：无头 Chrome +
SwiftShader 软渲染），不是真实用户设备。

## 1. 矩阵

| 维度 | 取值 |
|---|---|
| 素材源 | KoNViD-1k 真实内容 3 段：`10008004183`（原始 2057kbps，复杂）、`10102107193`（986kbps，平缓）、`10132105415`（1202kbps） |
| 空间参数 | 960x540、原帧率（25fps / 29.97fps）、clip 时长即源时长 |
| 码率档位 | 200k / 300k / 600k / 1500k（三源全跑）；3000k（源1、源2） |
| 链路限速 | 0（不限速）/ 1000kbps（常规组）；150kbps / 100kbps（低带宽组） |
| 重复次数 | 每单元 2 次 |
| 客户端 | Chrome 158.0.8127.108 `--headless=new --use-angle=swiftshader` |

## 2. 样本量与分层

`samples.csv` 共 84 行，按 `quality_flag` 分层：

| quality_flag | 行数 | 含义 |
|---|---|---|
| `ok` | 40 | 1000kbps 常规档，可用 |
| `unlimited_noisy` | 16 | 0kbps 不限速档，信噪比差（同素材重复可差 15 倍），仅参考 |
| `interrupted_batch` | 15 | 源3 批次跑到一半被中断，含 1 个 timeout |
| `failed` | 13 | 源1 早期 12 次 `server_port_timeout`（profile/端口复用缺陷，已修） |

**为什么 0kbps 要单列**：不限速时 TTFF 退化为「本地取首帧」，由 Chrome 冷启动、
SwiftShader 首次着色器编译、OS page cache 主导，不再是链路受限场景。它不能与限速档
并列参与「码率 → TTFF」的回归，否则会把噪声当结论。

## 3. 文件

| 文件 | 作用 |
|---|---|
| `build_media.py` | 从 KoNViD 源生成各档素材并写 `media_manifest.json`（含 sha256 / 首关键帧字节数） |
| `merge_samples.py` | 合并多份 runner 输出，补齐 `first_kf_bytes`，打 `quality_flag` |
| `samples.csv` | 合并后的原始观测表（84 行） |
| `summary_lowbw.csv/.md` | 低带宽组（150k/100k）聚合，**主结论数据** |
| `summary_1000k.csv/.md` | 1000kbps 常规档聚合 |
| `summary_all.csv/.md` | 全量聚合（含噪声层） |
| `media_manifest.json` | 15 个素材的全部参数与首关键帧字节数 |
| `raw/` | 各次 runner 原始输出 CSV |

素材本体不入库（`media/*.mp4` 被 .gitignore），按 `build_media.py` 重建。

## 4. 复现

```powershell
$py = "D:\...\2.StreamQoELab\.venv\Scripts\python.exe"
$ff = "D:\...\ffmpeg\bin"
$p2 = "D:\...\2.StreamQoELab"
$k  = "D:\...\1.MediaQualityLab\data\input\datasets\konvid-1k"

# 1) 建素材（已存在则跳过编码，只看参数）
& $py "$p2\experiments\batch09_ttff\build_media.py" `
  --src "$k\10008004183.mp4" "$k\10102107193.mp4" "$k\10132105415.mp4" `
  --out <素材目录> --manifest "$p2\experiments\batch09_ttff\media_manifest.json" `
  --ffmpeg "$ff\ffmpeg.exe" --ffprobe "$ff\ffprobe.exe"

# 2) 跑测量（低带宽组）
& $py "$p2\tools\render_probe\runner.py" `
  --root <素材目录> --out "$p2\experiments\batch09_ttff\raw" `
  --media h264_200k_10008004183.mp4 h264_1500k_10008004183.mp4 h264_3000k_10008004183.mp4 `
          h264_200k_10102107193.mp4 h264_1500k_10102107193.mp4 h264_3000k_10102107193.mp4 `
  --kbps 150 100 --reps 2 --port-start 18500 --tag gB_lowbw `
  --ffprobe "$ff\ffprobe.exe"

# 3) 合并 + 聚合
& $py "$p2\experiments\batch09_ttff\merge_samples.py" `
  --raw-dir "$p2\experiments\batch09_ttff\raw" --media-dir <素材目录> `
  --out "$p2\experiments\batch09_ttff\samples.csv" --ffprobe "$ff\ffprobe.exe"

& $py "$p2\tools\render_probe\analyze.py" `
  --csv "$p2\experiments\batch09_ttff\samples.csv" --where source_batch=gB_lowbw `
  --out "$p2\experiments\batch09_ttff\summary_lowbw.md"

& $py "$p2\tools\render_probe\analyze.py" `
  --csv "$p2\experiments\batch09_ttff\samples.csv" --where quality_flag=ok kbps_limit=1000 `
  --out "$p2\experiments\batch09_ttff\summary_1000k.md"
```

`--where` 里 `kbps_limit=1000` 必须显式写：只写 `quality_flag=ok` 会把低带宽组一起算进来，
把 150k/100k 的样本混进「1000kbps 常规档」，这是早期版本踩过的坑。

反解列 `bytes_required_est` 固定用同一素材最小的两个非零带宽档计算，因此
`summary_lowbw` 与 `summary_all` 对同一素材给出同一个值（可与 CSV 对拍校验）。

端口要错开：`runner.py` 每样本一个端口、一个 uuid `--user-data-dir`。早期原型复用
profile 后出现连续 12 次 `server_port_timeout`，是 port/profile 竞争而非被测对象的问题。

## 5. 结论

见 `reports/batch09_ttff_render.md` 与 `docs/FINDINGS_v0.7.md`。

一句话：**同码率不同内容，起播延迟可差 3 倍；决定它的是首关键帧字节数，不是平均码率。**
