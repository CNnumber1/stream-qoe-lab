"""v0.12 播放器级超时可配置的回归测试。

背景：`player.html` 原先把播放器级硬超时硬编码成 25000 ms，超时的样本被记成
`timeout_25s`。batch14 里 75 kbit 档最高码率素材的成功样本 TTFF 已经到 22.0~22.2 s，
一半样本直接撞线，等于把 25 s 以上的真实 TTFF 全部记成删失，而 `runner.py --timeout`
放宽完全救不回来（那是等待 result 文件的另一层超时）。

修法：页面接受 URL 参数 `ptimeout`（毫秒），runner 侧暴露 `--player-timeout` 并拼进 URL；
默认不传时行为与历史批次完全一致（仍是 25000 ms，错误名仍是 `timeout_25s`）。

这些用例只钉"口径与默认值"，不真起 Chrome：
1. `run_once` 接受 `player_timeout` 且默认 None；
2. CLI 暴露 `--player-timeout`；
3. 页面里默认值仍是 25000，且错误名仍按 `timeout_<秒>s` 生成（历史批次可回溯）；
4. 页面确实从 URL 读 `ptimeout`，不是又写死一个常量。
"""
from __future__ import annotations

import importlib.util
import inspect
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "tools" / "render_probe" / "runner.py"
PLAYER = ROOT / "tools" / "render_probe" / "player.html"


def _load_module():
    spec = importlib.util.spec_from_file_location("render_probe_runner", RUNNER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load_module()


def test_run_once_accepts_player_timeout() -> None:
    params = inspect.signature(mod.run_once).parameters
    assert "player_timeout" in params
    assert params["player_timeout"].default is None


def test_cli_exposes_player_timeout() -> None:
    import subprocess
    import sys

    r = subprocess.run([sys.executable, str(RUNNER), "--help"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0
    assert "--player-timeout" in r.stdout


def test_player_default_timeout_unchanged() -> None:
    """默认必须仍是 25 s，否则历史 batch11~14 的口径不可比。"""
    html = PLAYER.read_text(encoding="utf-8")
    assert "q.get('ptimeout') || 25000" in html


def test_player_reads_ptimeout_and_names_error_by_seconds() -> None:
    html = PLAYER.read_text(encoding="utf-8")
    assert "ptimeout" in html
    # 错误名由实际超时秒数生成：25 s 仍是 timeout_25s，放宽后不会冒充 25 s 删失
    assert "'timeout_' + Math.round(hardTimeout / 1000) + 's'" in html
