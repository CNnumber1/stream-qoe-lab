# render_probe — 渲染侧首帧（TTFF）探针

测量「播放请求 → 首帧进入呈现管线」这一段。它把 P2 里原本只能做到 `MODEL_ONLY`
的用户侧起播延迟，推进到 `MEASURED`（测量环境=容器化无头客户端）。

## 1. 能力边界（先读这段）

**能测**：首帧是否被交到呈现管线、交到时距播放请求多少毫秒、限速链路下起播要等多久。

**不能测**（说了就是越界）：

| 不能说 | 原因 |
|---|---|
| 「真实用户 TTFF」 | 无头浏览器 + SwiftShader 软件栈，不等于任何真实设备 |
| 「用户可见首帧已测」 | 没有显示器物理出光、没有 vsync 相位 |
| 「显示器出光时刻」 | `expectedDisplayTime` 是合成器预计值，不是光电信号 |
| 「达标 / 满足业务阈值」 | 没有任何业务阈值参与本测量 |
| 「真机 GPU 硬解差异」 | SwiftShader 走 CPU 软解软合成 |

对外唯一可用的表述：**容器化无头客户端呈现 TTFF**（`MEASURED_IN=container-headless-swiftshader`）。

## 2. 文件

| 文件 | 作用 |
|---|---|
| `server.py` | 受限带宽点播服务：支持 Range 206、`--kbps` 平均码率限速（50ms 时间片）、`--host` 绑定监听地址（v0.9）、`POST /report` 回收页面结果 |
| `player.html` | 探针页：`preload=none`，就绪后设置 `src`+`play()` 作为 t0，用 `requestVideoFrameCallback` 取首帧呈现回调 |
| `runner.py` | 批量驱动：素材 × 限速档 × 重复次数，逐个起服务 + 无头 Chrome，输出 CSV；v0.9 增 `--host`、`--chrome-wrap`（如 `ip netns exec qoe`，root 下自动补 `--no-sandbox`） |
| `analyze.py` | 多份 CSV 聚合为 summary.csv / summary.md，并反解「起播所需字节数」 |
| `Dockerfile` | 容器化环境（chromium + SwiftShader + ffmpeg + iproute2） |
| `netem.sh` | 容器内 `eth0` 链路整形（v0.7 预留，未参与任何已发布结论） |
| `netem_lab.sh` | **v0.9 实测所用**：宿主 netns + veth 链路整形，Chrome 进 netns，netem 挂 `veth-host` egress；`up / apply / show / clear / down` |

## 3. 快速开始

Windows 本地（已验证环境：Chrome 158.0.8127.108，960x540 素材）：

```powershell
$py = "D:\...\2.StreamQoELab\.venv\Scripts\python.exe"
$probe = "D:\...\2.StreamQoELab\tools\render_probe"

& $py "$probe\runner.py" `
  --root  <素材目录> --out <输出目录> `
  --media a.mp4 b.mp4 --kbps 0 1000 150 --reps 2 `
  --tag batch09_ttff --port-start 18100 `
  --ffprobe <ffprobe.exe 路径>

& $py "$probe\analyze.py" --csv <输出目录>\batch09_ttff.csv --out <输出目录>\summary.md
```

`--port-start` 必须隔开，`runner.py` 每个样本用独立端口 + 独立 `--user-data-dir`
（uuid 后缀）。早期原型因复用 profile/端口出现连续 12 次 `server_port_timeout`，已修。

Docker（容器内无 GPU，走 SwiftShader）：

```sh
docker build -t strearnqoealab/render-probe:0.7 tools/render_probe
docker run --rm --cap-add=NET_ADMIN \
  -v $PWD/media:/media:ro -v $PWD/experiments/batch09_ttff:/out \
  strearnqoealab/render-probe:0.7 \
  --root /media --out /out/tmp --media h264_200k_x.mp4 --kbps 0 1000 --reps 3
```

## 4. 测量口径（写死，别改）

以页面在浏览器就绪（`readyState=complete` + 两次 rAF + 300ms 静默）后
设置 `src` 并 `play()` 的时刻为 **t0**：

- `ttff_render_ms` = 首帧 rVFC 回调 - t0
- `ttff_compositor_ms` = `meta.expectedDisplayTime` - t0
- `decode_ready_ms` = `loadeddata` - t0（解码侧，**不是**呈现侧，常为空）
- `playing_ms` = `playing` - t0

300ms 静默期是为了不把 Chrome 冷启动开销算进 TTFF；去掉它会引入数百毫秒噪声。

## 5. 为什么必须用 rVFC 而不是 loadeddata

低码率档下 `loadeddata` 经常**完全不触发**（首帧解码完成早于该事件轮询），
把解码侧事件当呈现侧会系统性低估起播延迟。batch09 的 24 个低带宽样本里
`decode_ready_ms` 有 20 个为空，只有 4 个有值，直接用会导致结论失真。

## 6. 首关键帧字节数这一列

`runner.py` 用 ffprobe 记录 `first_kf_bytes`（首个 I 帧尺寸）与 `media_bytes`。
v0.7 结论：**起播延迟主要由「起播所需字节数」决定，与平均码率只有弱相关**。
两个 1500k 素材文件都 1468KB，但首关键帧 37.8KB vs 10.3KB，TTFF 差 3.0 倍。
详见 `docs/FINDINGS_v0.7.md`。

## 6.5 链路整形链路（v0.9）

首次使用先 `chmod +x netem_lab.sh`（从 Windows 侧写入的文件不带执行位）。

```sh
sudo ./netem_lab.sh up
sudo ./netem_lab.sh apply --rate 100kbit --delay "20ms 10ms"
python server.py --root <素材> --port 18100 --host 10.9.0.1 --kbps 0
python runner.py  --root <素材> --out <输出> --kbps 0 --reps 2 \
  --host 10.9.0.1 --chrome-wrap 'ip netns exec qoe' --ffprobe /usr/bin/ffprobe
sudo ./netem_lab.sh down
```

判据是 `tc -s qdisc show dev veth-host` 的包量计数器，而不是「命令没报错」。
宿主管理网卡（`ens32` / SSH）不受影响。详见 `docs/FINDINGS_v0.9.md`、`experiments/batch11_netem/README.md`。

## 7. 已知限制

- `--kbps` 是应用层限速，不产生排队时延与突发；要研究链路队列行为用 `netem_lab.sh`（v0.9 已用它做交叉验证，见 `docs/FINDINGS_v0.9.md`）。
- `netem_lab.sh` 只整形下行（`veth-host` egress），上行请求未整形；netem 的 `rate` 精度受内核 HZ 与 burst 影响。
- 单机单进程串行跑，无并发竞争；并发场景未验证。
- 只测首帧，不测卡顿 / 重缓冲 / 播放中切换码率。
- 素材为 KoNViD-1k 真实内容重编码，`has_b_frames=2`，B 帧会推迟首帧可用时刻，
  与无 B 帧编码不可直接比较。
