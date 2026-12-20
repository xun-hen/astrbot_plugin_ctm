"""EVL（表达变异层）——当前只实现「分句」。

边界：只改标点/切分，不新增、不改写实词，不改变事实与承诺；
`evl.enabled=false` 时原样返回。
"""

from .context import ExpressionContext
from .filler import Filler
from .fuzzer import Fuzzer
from .imperfection import ImperfectionInjector
from .fragmenter import Fragmenter
from .pipeline import ExpressionPipeline
from .typing import TypingController

__all__ = ["ExpressionContext", "ExpressionPipeline", "Filler", "Fragmenter", "Fuzzer", "ImperfectionInjector", "TypingController"]
