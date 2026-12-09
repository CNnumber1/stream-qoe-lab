"""选档查表的口径测试：只做精确匹配，只判调用者给的约束。

这个脚本本身不测任何东西，它把 P1 的契约和 P2 的实测拼起来，所以测试要守住的
是「拼接过程不能自己发明东西」：不能插值、不能把缺测量当 0、不能在没给约束时
给出结论，也不能让契约覆盖不到的源被读成「更优」。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import select_rung as sr


def _contract(tmp_path: Path, points: list[dict]) -> Path:
    path = tmp_path / "ladder_contract.json"
    path.write_text(
        json.dumps(
            {
                "contract_version": "1.0",
                "producer": "MediaQualityLab",
                "source": {"point_table": "points.csv", "sha256": "deadbeef"},
                "points": points,
                "caveats": ["无阈值"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _point(codec: str, target: int, vmaf: float, vmaf_min: float) -> dict:
    return {
        "codec": codec,
        "target_bitrate_kbps": target,
        "measured_bitrate_kbps": float(target),
        "vmaf_mean": vmaf,
        "vmaf_min_worst": vmaf_min,
        "n_sequences": 6,
    }


def _row(contract_status: str = "MATCHED", vmaf: float | None = 96.2, dr: float = 0.942) -> dict:
    return {
        "profile": "rate_2000_konvid1500",
        "source_media": "src_konvid_1080p30_1500k.mp4",
        "source_content": "real",
        "source_measured_kbps": 1554.3,
        "contract_status": contract_status,
        "contract_vmaf_mean": vmaf,
        "contract_vmaf_min_worst": 84.35 if vmaf is not None else None,
        "delivery_ratio": dr,
        "steady_fps": 30.8,
        "window_fps": 30.7,
        "first_decode_ms": 1673.2,
        "server_discard_frames": 0.0,
        "rebuffering_ratio_model_only": 0.0,
        "stall_count_model_only": 0.0,
        "n": 2,
    }


def test_source_target_parsed_from_filename_only() -> None:
    assert sr.source_target_kbps("src_konvid_1080p30_1500k.mp4") == 1500
    assert sr.source_target_kbps("src_konvid_1080p30_3000k.mp4") == 3000
    # 合成源没有目标码率，绝不能猜一个
    assert sr.source_target_kbps("src_1080p30_10s.mp4") is None
    assert sr.source_target_kbps(None) is None


def test_contract_lookup_is_exact_and_never_interpolates(tmp_path: Path) -> None:
    path = _contract(tmp_path, [_point("libx264", 1500, 96.2, 84.35)])
    contract = sr.load_contract(path)

    assert sr.contract_point(contract, "libx264", 1500)["vmaf_mean"] == 96.2
    # 1600k 不是契约里的点：不就近取 1500，也不按码率插值
    assert sr.contract_point(contract, "libx264", 1600) is None
    assert sr.contract_point(contract, "libx265", 1500) is None


def test_rows_keep_missing_quality_as_none_not_zero(tmp_path: Path) -> None:
    path = _contract(tmp_path, [_point("libx264", 1500, 96.2, 84.35)])
    contract = sr.load_contract(path)
    summary = {
        "rate_2000_konvid1500": {
            "delivery_ratio_mean": "0.942",
            "steady_fps_mean": "30.8",
            "n": "2",
        },
        "rate_2000_konvid3000": {
            "delivery_ratio_mean": "0.568",
            "steady_fps_mean": "19.87",
            "n": "2",
        },
    }
    sources = {
        "rate_2000_konvid1500": {"src_konvid_1080p30_1500k.mp4"},
        "rate_2000_konvid3000": {"src_konvid_1080p30_3000k.mp4"},
    }
    rows = sr.build_rows(contract, summary, sources, {}, "libx264")

    by_source = {r["source_media"]: r for r in rows}
    matched = by_source["src_konvid_1080p30_1500k.mp4"]
    assert matched["contract_status"] == "MATCHED"
    assert matched["contract_vmaf_mean"] == pytest.approx(96.2)

    outside = by_source["src_konvid_1080p30_3000k.mp4"]
    assert outside["contract_status"] == "OUT_OF_CONTRACT"
    assert outside["contract_vmaf_mean"] is None
    assert outside["contract_vmaf_min_worst"] is None


def test_no_constraints_means_no_verdict() -> None:
    rows = sr.apply_constraints([_row()], None, None, None)
    assert rows[0]["verdict"] == "unconstrained"
    assert set(rows[0]["constraints"].values()) == {"not-required"}


def test_constraints_are_judged_only_where_values_exist() -> None:
    rows = sr.apply_constraints(
        [_row(), _row(vmaf=None, dr=0.568)],
        min_vmaf=90.0,
        min_delivery_ratio=None,
        max_rebuffering_ratio=None,
    )

    assert rows[0]["verdict"] == "pass"
    # 缺质量值不是「满足」也不是「不满足」，是缺测量
    assert rows[1]["verdict"] == "missing"
    assert rows[1]["constraints"]["min_vmaf"] == "missing"


def test_out_of_contract_row_cannot_be_reported_as_plain_pass() -> None:
    rows = sr.apply_constraints([_row(contract_status="OUT_OF_CONTRACT", vmaf=None)], None, 0.9, None)
    assert rows[0]["verdict"] == "pass-network-only"
    assert rows[0]["quality_side"] == "not-covered"


def test_render_without_constraints_says_it_has_no_conclusion(tmp_path: Path) -> None:
    contract = sr.load_contract(_contract(tmp_path, [_point("libx264", 1500, 96.2, 84.35)]))
    rows = sr.apply_constraints([_row()], None, None, None)
    text = sr.render_markdown(
        rows,
        contract,
        "batch_x",
        {"min_vmaf": None, "min_delivery_ratio": None, "max_rebuffering_ratio": None},
    )

    assert "不输出选档结论" in text
    assert "MODEL_ONLY" in text
    # 联合表段不得出现判定词；头部那句「不做合格判定」是免责说明，单独排除
    table = text.split("## 联合表")[1].split("## 约束与判定")[0]
    for forbidden in ("PASS", "FAIL", "合格", "达标"):
        assert forbidden not in table
