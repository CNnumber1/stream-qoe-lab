"""v0.8 runner 的 profile 清理边界测试。

背景：每个样本一个 uuid Chrome profile，单个约 16MB；batch10 跑完在
`experiments/batch10_extend/raw/_profiles/` 留下 430 个目录 / 8 万文件 / 6.8GB。
不清理会把实验盘吃满，所以清理逻辑要有测试钉住：

1. 目录存在 → 整个删掉，并返回释放字节数；
2. 目录不存在 → 返回 0，不抛异常（清两次也不算错）；
3. 清理失败（Windows 文件占用）→ 静默，不能把样本判失败。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "tools" / "render_probe" / "runner.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("render_probe_runner", RUNNER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load_module()


def make_profile(root: Path, payload: int = 4096) -> Path:
    prof = root / "p18101_deadbeef"
    (prof / "Default" / "Cache").mkdir(parents=True)
    (prof / "Local State").write_bytes(b"x" * payload)
    (prof / "Default" / "Cache" / "data_0").write_bytes(b"y" * payload)
    return prof


def test_purge_profile_removes_tree_and_reports_bytes(tmp_path: Path) -> None:
    prof = make_profile(tmp_path)
    freed = mod.purge_profile(prof)
    assert not prof.exists()
    assert freed == 8192


def test_purge_profile_missing_is_noop(tmp_path: Path) -> None:
    assert mod.purge_profile(tmp_path / "not_there") == 0


def test_purge_profile_survives_partial_failure(tmp_path: Path, monkeypatch) -> None:
    """真的删不掉时（Windows 句柄占用）只能静默，不得把测量结果带崩。"""
    prof = make_profile(tmp_path)

    def boom(*_a, **_kw):
        raise OSError("file in use")

    monkeypatch.setattr(mod.shutil, "rmtree", boom)
    assert mod.purge_profile(prof) == 8192  # 已统计到的字节照常返回
    assert prof.exists()


def test_run_once_signature_has_keep_profile() -> None:
    """`--keep-profiles` 必须能一路传进 run_once，否则清理无法关闭。"""
    import inspect

    params = inspect.signature(mod.run_once).parameters
    assert "keep_profile" in params
    assert params["keep_profile"].default is False


@pytest.mark.parametrize("flag", ["--keep-profiles"])
def test_cli_exposes_keep_profiles(flag: str) -> None:
    """CLI 参数存在性：靠 --help 文本判断，不真起浏览器。"""
    import subprocess
    import sys

    r = subprocess.run([sys.executable, str(RUNNER), "--help"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0
    assert flag in r.stdout
