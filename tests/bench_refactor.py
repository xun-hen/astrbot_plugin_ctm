"""阶段 0+1 延迟基线（不进入 unittest 自动发现）。

用法：python tests/bench_refactor.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import load_config  # noqa: E402
from astrbot_plugin_ctm.ctm.topic_judge import heuristic  # noqa: E402
from astrbot_plugin_ctm.ctm.topic_state import TopicNode, TopicState  # noqa: E402


def bench(label, fn, n=2000):
    start = time.perf_counter()
    for _ in range(n):
        fn()
    elapsed = (time.perf_counter() - start) * 1000 / n
    print(f"{label}: {elapsed:.4f} ms/op ({n} ops)")


def main() -> None:
    state = TopicState(
        session_id="s",
        stack=[
            TopicNode(
                topic_id=1,
                title="电路板设计",
                summary="电阻阻值计算",
                created_at=1.0,
                last_active_at=1.0,
            )
        ],
        current_topic="电路板设计",
    )
    bench("load_config(default)", lambda: load_config({}))
    bench(
        "heuristic:continue",
        lambda: heuristic("我的电阻应该用多大", state, now=1000000.0),
    )
    bench(
        "heuristic:new_topic",
        lambda: heuristic("我昨天去爬山了风景很好", state, now=1000000.0),
    )


if __name__ == "__main__":
    main()
