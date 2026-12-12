# -*- coding: utf-8 -*-
"""让测试能直接 import 项目内的非包脚本（src/control、src/orchestrator、tools）。

为什么不改造成标准包：本项目当前的运行方式是「脚本直跑」
（`python src/orchestrator/run_experiment.py`、`python tools/verify_decoder.py`），
实验目录里记录的也是这种路径。为了加测试而重排目录会改动所有已有实验的引用，
风险高于收益。所以测试侧只做 sys.path 注入，被测代码保持原样。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for rel in ("", "src", "src/control", "src/orchestrator", "tools"):
    p = ROOT / rel
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
