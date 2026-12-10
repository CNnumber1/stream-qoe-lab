"""batch09_ttff 素材构建：把 KoNViD-1k 源转成固定档位 H.264 素材，并写 manifest。

素材不入库（`media/*.mp4` 在 .gitignore 内），靠本脚本 + manifest 复现。

## 编码参数（各档一致，只变 bitrate）

    -c:v libx264 -profile:v main -pix_fmt yuv420p -preset medium
    -b:v <档位> -maxrate <档位> -bufsize <2x档位>
    -g <fps> (25fps 用 25，29.97fps 用 30) -sc_threshold 0
    -an -movflags +faststart

`-sc_threshold 0` 关掉场景切换插入关键帧，保证 GOP 结构可比；
`+faststart` 把 moov 前置，否则起播要先下载到文件尾部，TTFF 会被 moov 位置主导。

## 为什么每档都要记 first_kf_bytes

v0.7 结论：起播延迟由「起播所需字节数」决定，而它主要由首关键帧大小决定。
同为 1500k、文件都是 1468KB 的两个素材（源1 复杂内容 / 源2 平缓内容），
首关键帧 37.8KB vs 10.3KB，150kbps 下 TTFF 5206ms vs 1710ms，差 3.0 倍。
所以档位表里必须带首关键帧字节数，否则无法解释同码率的巨大差异。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

ENCODE = (
    "-c:v libx264 -profile:v main -pix_fmt yuv420p -preset medium "
    "-sc_threshold 0 -an -movflags +faststart"
)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def probe(ffprobe: str, path: Path) -> dict:
    out = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,r_frame_rate,bit_rate,nb_frames",
         "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    j = json.loads(out)
    st = (j.get("streams") or [{}])[0]
    fmt = j.get("format") or {}
    return {
        "width": st.get("width"),
        "height": st.get("height"),
        "fps": st.get("r_frame_rate"),
        "measured_bitrate_kbps": round(int(st.get("bit_rate") or 0) / 1000, 1),
        "frames": int(st["nb_frames"]) if st.get("nb_frames") else None,
        "duration_s": round(float(fmt.get("duration") or 0), 2),
    }


def first_kf(ffprobe: str, path: Path) -> int | None:
    out = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "packet=size,flags", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    for line in out.splitlines():
        p = line.split(",")
        if len(p) >= 2 and "K" in p[1]:
            return int(p[0])
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", nargs="+", required=True, help="源视频（KoNViD-1k 原始 960x540）")
    ap.add_argument("--out", required=True, help="素材输出目录")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--ffprobe", default="ffprobe")
    ap.add_argument("--ladder", nargs="+", type=int, default=[200, 300, 600, 1500])
    ap.add_argument("--extra", nargs="*", type=int, default=[3000],
                    help="额外档位（v0.7 原来只加到 1500k，本批补 3000k 覆盖首关键帧更大的素材）")
    ap.add_argument("--batch", default="batch09_ttff")
    ap.add_argument("--merge", action="store_true",
                    help="把本次结果并入已有 manifest，而不是覆盖（分批构建同一次实验时用）")
    a = ap.parse_args()

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    assets = []

    for src in a.src:
        sp = Path(src)
        sid = sp.stem
        for k in list(a.ladder) + list(a.extra):
            dst = out / f"h264_{k}k_{sid}.mp4"
            cmd = (f'{a.ffmpeg} -y -i "{sp}" -b:v {k}k -maxrate {k}k '
                   f'-bufsize {2 * k}k {ENCODE} "{dst}"')
            if not dst.exists():
                subprocess.run(cmd, shell=True, check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            info = probe(a.ffprobe, dst)
            gop = 30 if info["fps"] in ("2997/100", "30000/1001") else 25
            assets.append({
                "file": dst.name,
                "role": f"render-probe ladder {k}k",
                "content": "real",
                "source": src,
                "target_kbps": k,
                "size_bytes": dst.stat().st_size,
                "sha256": sha256(dst),
                "first_kf_bytes": first_kf(a.ffprobe, dst),
                "gop": gop,
                **info,
                "note": "KoNViD-1k 真实内容重编码；同素材各档只变码率，GOP/分辨率/时长/编码 profile 一致",
            })
            print(f"{dst.name}: {dst.stat().st_size} B, first_kf={assets[-1]['first_kf_bytes']}, "
                  f"bitrate={info['measured_bitrate_kbps']}k")

    mpath = Path(a.manifest)
    if a.merge and mpath.exists():
        old = json.loads(mpath.read_text(encoding="utf-8"))
        keep = [x for x in old.get("assets", []) if x["file"] not in {y["file"] for y in assets}]
        assets = keep + assets
    mpath.write_text(
        json.dumps({"batch": a.batch, "assets": assets},
                   ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(f"manifest -> {a.manifest}  ({len(assets)} assets)")


if __name__ == "__main__":
    main()
