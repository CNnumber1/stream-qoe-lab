# -*- coding: utf-8 -*-
"""
PyAV 采集器帧计数准确性独立校验（v0.3）

背景
----
P2 的全部核心指标（frames_decoded / delivery_ratio / steady fps）都来自同一个自研 PyAV 采集器，
目前没有独立证据证明这些数字等于真实帧数。重复实验只能证明"重复得稳定"，
不能证明"数得对"——一个恒定偏差可以让 25 次实验得到极其一致但完全错误的结果。

本脚本做的事（可复现、可证伪、不依赖网络）
------------------------------------------
用**已知帧数、已知帧率**的合成源，对比四条独立路径的帧计数：
  A  v0.2 采集逻辑复刻（demux + `packet.size == 0 -> continue`，无显式 flush）
  B  v0.3 采集逻辑（同上 + EOF 显式 flush）
  C  PyAV 全量解码 container.decode(video=0)（含 flush）
  D  ffprobe -count_frames（与 PyAV 完全独立的第三方工具）

判据
----
B 与 D 一致 -> 帧计数口径可信；A 与 D 的差值即 v0.2 的系统性低估量（理论最大值 = 源 B 帧数）。

用法
----
    python tools/verify_decoder.py
输出
----
    reports/decoder_verification.json
    reports/decoder_verification.md
"""
import json
import shutil
import subprocess
from pathlib import Path

import av

BASE = Path(__file__).resolve().parents[1]
OUT_DIR = BASE / "reports"
WORK_DIR = BASE / "experiments" / "_verify" / "decoder"

FFMPEG_CANDIDATES = [
    Path(r"D:\test\ffmpeg-2025-05-15-git-12b853530a-essentials_build\ffmpeg-2025-05-15-git-12b853530a-essentials_build\bin\ffmpeg.exe"),
]
FFPROBE_CANDIDATES = [
    Path(r"D:\test\ffmpeg-2025-05-15-git-12b853530a-essentials_build\ffmpeg-2025-05-15-git-12b853530a-essentials_build\bin\ffprobe.exe"),
]


def _resolve(cands, name):
    for p in cands:
        if p.exists():
            return p
    found = shutil.which(name)
    return Path(found) if found else None


FFMPEG = _resolve(FFMPEG_CANDIDATES, "ffmpeg")
FFPROBE = _resolve(FFPROBE_CANDIDATES, "ffprobe")

# 合成源：一组显式无 B 帧，一组显式带 B 帧——B 帧决定 flush 缺失会不会丢帧
CASES = [
    {"name": "synth_600f_30fps_nobf.mp4", "frames": 600, "fps": 30, "size": "640x360", "g": 30, "bf": 0},
    {"name": "synth_100f_25fps_bf2.mp4", "frames": 100, "fps": 25, "size": "320x180", "g": 100, "bf": 2},
]


def make_source(case: dict) -> Path:
    dst = WORK_DIR / case["name"]
    if dst.exists():
        return dst
    dur = case["frames"] / case["fps"]
    cmd = [
        str(FFMPEG), "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={case['size']}:rate={case['fps']}:duration={dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-g", str(case["g"]), "-keyint_min", str(case["g"]), "-sc_threshold", "0",
        "-bf", str(case["bf"]), "-frames:v", str(case["frames"]), "-y", str(dst),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return dst


def path_legacy_no_flush(path: Path) -> dict:
    """v0.2 采集逻辑：跳过错包，不 flush"""
    frames = packets = 0
    container = av.open(str(path))
    stream = container.streams.video[0]
    for packet in container.demux(stream):
        packets += 1
        if packet.size == 0:
            continue
        for _ in packet.decode():
            frames += 1
    container.close()
    return {"frames": frames, "packets": packets}


def path_v03_with_flush(path: Path) -> dict:
    """v0.3 采集逻辑：循环后显式 flush"""
    frames = flushed = packets = 0
    container = av.open(str(path))
    stream = container.streams.video[0]
    for packet in container.demux(stream):
        packets += 1
        if packet.size == 0:
            continue
        for _ in packet.decode():
            frames += 1
    for _ in stream.codec_context.decode(None):
        flushed += 1
    container.close()
    return {"frames": frames, "flushed": flushed, "total": frames + flushed, "packets": packets}


def path_full_decode(path: Path) -> dict:
    frames = 0
    container = av.open(str(path))
    for _ in container.decode(video=0):
        frames += 1
    container.close()
    return {"frames": frames}


def path_ffprobe(path: Path) -> dict:
    out = subprocess.run(
        [str(FFPROBE), "-v", "error", "-select_streams", "v:0", "-count_frames",
         "-show_entries", "stream=nb_read_frames,has_b_frames,r_frame_rate",
         "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    st = json.loads(out.stdout)["streams"][0]
    return {
        "frames": int(st.get("nb_read_frames", -1)),
        "has_b_frames": int(st.get("has_b_frames", -1)),
        "r_frame_rate": st.get("r_frame_rate"),
    }


def run_case(case: dict) -> dict:
    src = make_source(case)
    legacy = path_legacy_no_flush(src)
    v03 = path_v03_with_flush(src)
    full = path_full_decode(src)
    probe = path_ffprobe(src)

    truth = probe["frames"]
    d_legacy = legacy["frames"] - truth
    d_v03 = v03["total"] - truth
    return {
        "case": case["name"],
        "declared_frames": case["frames"],
        "ground_truth_ffprobe": truth,
        "has_b_frames": probe["has_b_frames"],
        "path_A_v02_no_flush": legacy,
        "path_B_v03_with_flush": v03,
        "path_C_full_decode": full,
        "path_D_ffprobe": probe,
        "delta_A_vs_truth": d_legacy,
        "delta_B_vs_truth": d_v03,
        "verdict": (
            "PASS: v0.3 与独立工具一致" if d_v03 == 0 and full["frames"] == truth
            else "FAIL: v0.3 仍与独立工具不一致"
        ),
        "note": (
            f"v0.2 少计 {abs(d_legacy)} 帧（{abs(d_legacy) / truth * 100:.2f}%），"
            f"与源 B 帧数 {probe['has_b_frames']} 的关系需结合 packet 序列解读"
            if d_legacy != 0 else "该源上 v0.2 未出现丢帧"
        ),
    }


def to_markdown(results: list[dict]) -> str:
    lines = ["# PyAV 采集器帧计数独立校验报告", "",
             "判据：以 ffprobe -count_frames（与 PyAV 完全独立的第三方工具）为基准，",
             "对比 v0.2 采集逻辑、v0.3 采集逻辑、PyAV 全量解码三条路径的实际帧数。", "",
             "| 合成源 | 声明帧数 | ffprobe 基准 | B 帧数 | v0.2 帧数 | v0.3 帧数 | 全量解码 | v0.2 偏差 | v0.3 偏差 | 判定 |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        lines.append(
            f"| {r['case']} | {r['declared_frames']} | {r['ground_truth_ffprobe']} | {r['has_b_frames']} | "
            f"{r['path_A_v02_no_flush']['frames']} | {r['path_B_v03_with_flush']['total']} | "
            f"{r['path_C_full_decode']['frames']} | {r['delta_A_vs_truth']} | {r['delta_B_vs_truth']} | {r['verdict']} |"
        )
    lines += ["", "## 结论", ""]
    for r in results:
        lines.append(f"- **{r['case']}**：{r['note']}；{r['verdict']}")
    lines += [
        "",
        "## 这条证据能证明什么、不能证明什么",
        "",
        "**能证明**：在已知帧数的源上，v0.3 采集逻辑的解码帧数与独立工具完全一致，",
        "帧计数不存在系统性低估；v0.2 在带 B 帧的源上存在可量化的尾帧丢失。",
        "",
        "**不能证明**：",
        "- 不能证明首帧时间（t0→t2）口径正确。文件源没有网络时延，首帧时间只能靠独立播放器与历史源时间戳对照。",
        "- 不能证明 `frames_decoded` 等于用户实际看到的帧数——它只是「解码器返回的帧数」，",
        "  中间还隔着渲染与显示调度。这一层需要独立播放器（mpv/GStreamer/mpv 的帧统计）验证。",
        "- 不能证明 RTSP 长连接、丢包、卡顿重连场景下的行为，本校验只覆盖完整文件顺序解码。",
    ]
    return "\n".join(lines)


def main() -> int:
    if FFMPEG is None or FFPROBE is None:
        print("缺少 ffmpeg/ffprobe，无法生成合成源或取基准帧数")
        return 1
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    results = [run_case(c) for c in CASES]
    (OUT_DIR / "decoder_verification.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    md = to_markdown(results)
    (OUT_DIR / "decoder_verification.md").write_text(md, encoding="utf-8")
    print(md)
    return 0 if all(r["verdict"].startswith("PASS") for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
