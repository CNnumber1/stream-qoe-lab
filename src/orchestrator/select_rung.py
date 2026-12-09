"""跨项目选档查表：把 P1 的编码契约和 P2 的网络实测拼成一张表。

这个脚本回答的是「在这个网络档位下，选哪一档码率」——但它不替任何人做决定：

* 质量侧的数字来自 P1 导出的 ``ladder_contract.json``（实测 VMAF/码率），本脚本只读不算；
* 网络侧的数字来自本批次实测（交付率、稳态 fps、服务端丢帧、模型重缓冲），也不重新推算；
* 是否「够用」由调用者在命令行上显式给约束（``--min-vmaf`` / ``--min-delivery-ratio`` /
  ``--max-rebuffering-ratio``），**脚本内不内置任何默认阈值**。不给约束时只出表、不选档。

三条硬规则：

1. 只做精确匹配：源文件名里的目标码率（``_1500k``）必须等于契约里某个 ``target_bitrate_kbps``，
   档与档之间不插值，匹配不上就标 ``OUT_OF_CONTRACT``，并把原因写出来。
2. 契约覆盖不到的源（例如 3000k、以及合成源）不会有 VMAF 数字，是空白，不是 0。
3. 模型值（重缓冲）单独标注 ``MODEL_ONLY``，不参与「实测」口径的表述。
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parents[2]
EXP_ROOT = BASE / "experiments"
MEDIA_MANIFEST = BASE / "media" / "manifest.json"
REPORTS = BASE / "reports"

#: 源文件名里的目标码率，例如 ``src_konvid_1080p30_1500k.mp4`` -> 1500。
_SOURCE_RATE = re.compile(r"_(\d+)k\.mp4$", re.IGNORECASE)


def load_contract(path: Path) -> dict[str, Any]:
    """读 P1 契约；只做形状校验，不改写任何数字。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if "points" not in data:
        raise SystemExit(f"契约文件缺少 points 段：{path}")
    return data


def contract_point(contract: dict[str, Any], codec: str, target_kbps: int) -> dict[str, Any] | None:
    """精确匹配 (codec, target)；不插值，不就近取。"""
    for point in contract["points"]:
        if point["codec"] == codec and point["target_bitrate_kbps"] == target_kbps:
            return point
    return None


def source_target_kbps(filename: str | None) -> int | None:
    """从源文件名解析目标码率；解析不出（合成源）返回 None。"""
    if not filename:
        return None
    match = _SOURCE_RATE.search(filename)
    return int(match.group(1)) if match else None


def load_media_assets() -> dict[str, dict[str, Any]]:
    """源文件名 -> 资产元数据（实测码率、内容类型）。"""
    if not MEDIA_MANIFEST.exists():
        return {}
    data = json.loads(MEDIA_MANIFEST.read_text(encoding="utf-8"))
    assets = data.get("assets") or []
    return {a["file"]: a for a in assets if "file" in a}


def load_summary(batch_dir: Path) -> dict[str, dict[str, float]]:
    path = batch_dir / "summary.csv"
    if not path.exists():
        raise SystemExit(f"批次缺少 summary.csv，先跑 analyze.py：{path}")
    with open(path, newline="", encoding="utf-8-sig") as f:
        return {row["profile"]: row for row in csv.DictReader(f)}


def load_sources(batch_dir: Path) -> dict[str, set[str]]:
    """profile -> 本批次该档位实际用过的源文件集合。"""
    path = batch_dir / "index.csv"
    if not path.exists():
        raise SystemExit(f"批次缺少 index.csv：{path}")
    out: dict[str, set[str]] = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if (row.get("status") or "") != "ok":
                continue
            out.setdefault(row["profile"], set()).add(row.get("source_media") or "")
    return out


def _num(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def build_rows(
    contract: dict[str, Any],
    summary: dict[str, dict[str, float]],
    sources: dict[str, set[str]],
    assets: dict[str, dict[str, Any]],
    codec: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for profile in sorted(sources):
        agg = summary.get(profile, {})
        for source in sorted(sources[profile]):
            asset = assets.get(source, {})
            target = source_target_kbps(source)
            point = contract_point(contract, codec, target) if target else None
            if point:
                status = "MATCHED"
            elif target:
                status = "OUT_OF_CONTRACT"
            else:
                status = "NO_TARGET_IN_NAME"
            rows.append(
                {
                    "profile": profile,
                    "source_media": source,
                    "source_content": asset.get("content", "unknown"),
                    "source_measured_kbps": asset.get("measured_bitrate_kbps"),
                    "contract_status": status,
                    "contract_codec": point["codec"] if point else None,
                    "contract_target_kbps": target,
                    "contract_vmaf_mean": point["vmaf_mean"] if point else None,
                    "contract_vmaf_min_worst": point["vmaf_min_worst"] if point else None,
                    "delivery_ratio": _num(agg.get("delivery_ratio_mean")),
                    "steady_fps": _num(agg.get("steady_fps_mean")),
                    "window_fps": _num(agg.get("window_fps_mean")),
                    "first_decode_ms": _num(agg.get("first_decode_ms_mean")),
                    "server_discard_frames": _num(agg.get("server_discard_frames_mean")),
                    "rebuffering_ratio_model_only": _num(agg.get("rebuffering_ratio_mean")),
                    "stall_count_model_only": _num(agg.get("stall_count_mean")),
                    "n": int(_num(agg.get("n")) or 0),
                }
            )
    return rows


def apply_constraints(
    rows: list[dict[str, Any]],
    min_vmaf: float | None,
    min_delivery_ratio: float | None,
    max_rebuffering_ratio: float | None,
) -> list[dict[str, Any]]:
    """只对调用者显式给出的约束判定；没给的一律记为 not-required。"""
    for row in rows:
        checks: dict[str, str] = {}
        if min_vmaf is None:
            checks["min_vmaf"] = "not-required"
        elif row["contract_vmaf_mean"] is None:
            checks["min_vmaf"] = "missing"
        else:
            checks["min_vmaf"] = "pass" if row["contract_vmaf_mean"] >= min_vmaf else "fail"
        if min_delivery_ratio is None:
            checks["min_delivery_ratio"] = "not-required"
        elif row["delivery_ratio"] is None:
            checks["min_delivery_ratio"] = "missing"
        else:
            checks["min_delivery_ratio"] = (
                "pass" if row["delivery_ratio"] >= min_delivery_ratio else "fail"
            )
        if max_rebuffering_ratio is None:
            checks["max_rebuffering_ratio"] = "not-required"
        elif row["rebuffering_ratio_model_only"] is None:
            checks["max_rebuffering_ratio"] = "missing"
        else:
            checks["max_rebuffering_ratio"] = (
                "pass" if row["rebuffering_ratio_model_only"] <= max_rebuffering_ratio else "fail"
            )
        row["constraints"] = checks
        row["verdict"] = "fail" if "fail" in checks.values() else (
            "missing" if "missing" in checks.values() else (
                "unconstrained" if all(v == "not-required" for v in checks.values()) else "pass"
            )
        )
        # 契约没覆盖到的源，质量侧永远不可判定：网络侧「满足」不能被读成「这档更好」
        if row["contract_status"] != "MATCHED":
            row["quality_side"] = "not-covered"
            if row["verdict"] == "pass":
                row["verdict"] = "pass-network-only"
        else:
            row["quality_side"] = "covered"
    return rows


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def render_markdown(
    rows: list[dict[str, Any]],
    contract: dict[str, Any],
    batch: str,
    constraints: dict[str, float | None],
) -> str:
    lines = [
        "# 跨项目选档查表（P1 编码契约 × P2 网络实测）",
        "",
        f"- 批次：`experiments/{batch}`（analyze.py 汇总）",
        f"- 契约：`{contract['producer']} v{contract['contract_version']}`，"
        f"来源 `{contract['source']['point_table']}`，sha256 `{contract['source']['sha256'][:16]}…`",
        "- 匹配规则：源文件名里的目标码率必须精确等于契约里的 `target_bitrate_kbps`，档间不插值。",
        "- 约束：由调用者显式给出；未给即 `not-required`，本表不做任何「合格」判定。",
        "",
        "## 联合表",
        "",
        "| 网络档位 | 源文件 | 源内容 | 源实测码率 kbps | 契约状态 | 契约 VMAF | 最差帧 VMAF | 交付率 | 稳态 fps | 首帧解码 ms | 服务端丢帧 | 重缓冲占比（MODEL_ONLY） |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            "| "
            + " | ".join(
                [
                    row["profile"],
                    f"`{row['source_media']}`",
                    row["source_content"],
                    _fmt(row["source_measured_kbps"], 1),
                    row["contract_status"],
                    _fmt(row["contract_vmaf_mean"], 2),
                    _fmt(row["contract_vmaf_min_worst"], 2),
                    _fmt(row["delivery_ratio"]),
                    _fmt(row["steady_fps"], 2),
                    _fmt(row["first_decode_ms"], 1),
                    _fmt(row["server_discard_frames"], 1),
                    _fmt(row["rebuffering_ratio_model_only"]),
                ]
            )
            + " |"
        )

    given = {k: v for k, v in constraints.items() if v is not None}
    lines += ["", "## 约束与判定", ""]
    if not given:
        lines.append(
            "本次没有给任何约束，因此本表**不输出选档结论**。"
            "需要结论时显式给出约束，例如 `--min-delivery-ratio 0.9`。"
        )
    else:
        lines.append("生效约束：" + "，".join(f"`{k}={v}`" for k, v in given.items()))
        lines.append("")
        marks = {
            "pass": "满足",
            "fail": "不满足",
            "missing": "缺测量值",
            "pass-network-only": "网络侧满足，但编码侧无契约点、质量不可判定",
            "unconstrained": "无约束",
        }
        for row in rows:
            lines.append(
                f"- `{row['profile']}` + `{row['source_media']}`：{marks[row['verdict']]}"
            )

    lines += [
        "",
        "## 口径边界",
        "",
        f"- 契约覆盖的码率点仅 {sorted({p['target_bitrate_kbps'] for p in contract['points']})} kbps，"
        "超出范围的源（如 3000k）标 `OUT_OF_CONTRACT`，不插值、不外推。",
        "- 「源实测码率」来自 `media/manifest.json` 的容器实测值，不是目标码率。",
        "- 交付率 = 采集到的总帧数 /（采集时长 × 30fps），非用户可见指标。",
        "- 重缓冲占比与卡顿次数全部是播放器缓冲模型的推算值（MODEL_ONLY），不是播放器实测。",
        "- 首帧解码时间包含「等下一个 IDR」的相位等待，档间比较需谨慎，绝对值不代表网络时延。",
        "- 合成源（`src_1080p30_10s.mp4`）没有契约点：契约来自真实内容的 RD 实验。",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="跨项目选档查表：P1 编码契约 × P2 网络实测")
    ap.add_argument("--batch", required=True, help="已由 analyze.py 汇总过的批次名")
    ap.add_argument("--contract", required=True, help="P1 导出的 ladder_contract.json 路径")
    ap.add_argument("--codec", default="libx264", help="契约里取哪个编码器的点（默认 libx264，与素材一致）")
    ap.add_argument("--min-vmaf", type=float, default=None, help="调用者给的质量下界；不填则不判")
    ap.add_argument("--min-delivery-ratio", type=float, default=None, help="调用者给的交付率下界；不填则不判")
    ap.add_argument("--max-rebuffering-ratio", type=float, default=None, help="调用者给的重缓冲占比上界；不填则不判")
    ap.add_argument("--out-prefix", default=None, help="输出前缀，默认 reports/selection_<batch>")
    args = ap.parse_args()

    batch_dir = EXP_ROOT / args.batch
    if not batch_dir.exists():
        print(f"批次目录不存在：{batch_dir}")
        return 2
    contract_path = Path(args.contract)
    if not contract_path.exists():
        print(f"契约文件不存在：{contract_path}")
        return 2

    contract = load_contract(contract_path)
    summary = load_summary(batch_dir)
    sources = load_sources(batch_dir)
    assets = load_media_assets()

    rows = build_rows(contract, summary, sources, assets, args.codec)
    constraints = {
        "min_vmaf": args.min_vmaf,
        "min_delivery_ratio": args.min_delivery_ratio,
        "max_rebuffering_ratio": args.max_rebuffering_ratio,
    }
    rows = apply_constraints(
        rows, args.min_vmaf, args.min_delivery_ratio, args.max_rebuffering_ratio
    )

    prefix = Path(args.out_prefix) if args.out_prefix else REPORTS / f"selection_{args.batch}"
    prefix.parent.mkdir(parents=True, exist_ok=True)
    md_path = prefix.with_suffix(".md")
    json_path = prefix.with_suffix(".json")
    md_path.write_text(render_markdown(rows, contract, args.batch, constraints), encoding="utf-8")
    json_path.write_text(
        json.dumps(
            {
                "batch": args.batch,
                "contract": {
                    "producer": contract["producer"],
                    "contract_version": contract["contract_version"],
                    "point_table": contract["source"]["point_table"],
                    "sha256": contract["source"]["sha256"],
                },
                "codec": args.codec,
                "constraints": constraints,
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(render_markdown(rows, contract, args.batch, constraints))
    print(f"wrote: {md_path}")
    print(f"wrote: {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
