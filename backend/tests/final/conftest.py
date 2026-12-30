import atexit
import importlib
import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

STUB = "\"\"\"\nTEST STUB — DO NOT SHIP.\n\nMinimal local stand-in for the ForexMind engine's `backend/app/strategies/base.py`,\nwhich we do not have. It exists only so the strategy modules\n(`from .base import BaseStrategy, Candidate`) can be imported and unit-tested here.\nThe real engine's BaseStrategy / Candidate may differ in details (e.g. detect_signal\nwalk-back, extra Candidate fields). Delete this folder before copying modules into the repo.\n\"\"\"\nfrom __future__ import annotations\n\nfrom dataclasses import dataclass, field\nfrom typing import Any, Dict, List, Optional\n\nimport pandas as pd\n\n\n@dataclass\nclass Candidate:\n    strategy_id: str\n    market: str\n    timeframe: str\n    direction: str\n    candle_time: str\n    entry: float\n    entry_zone: List[float]\n    sl: float\n    tps: List[float]\n    risk: float\n    rr_primary: float\n    score: float = 50\n    score_components: Dict[str, float] = field(default_factory=dict)\n    checks: List[Dict[str, Any]] = field(default_factory=list)\n    analysis: str = \"\"\n    params: Dict[str, Any] = field(default_factory=dict)\n    params_version: str = \"1.0\"\n    extra: Dict[str, Any] = field(default_factory=dict)\n    metadata: Dict[str, Any] = field(default_factory=dict)\n    strategy_version: Optional[str] = None\n\n\nclass BaseStrategy:\n    id = \"\"\n    name = \"\"\n    short_name = \"\"\n    description = \"\"\n    version = \"1.0\"\n    markets: List[str] = []\n    timeframes: List[str] = []\n    min_bars = 0\n    base_params: Dict[str, Any] = {}\n    experiment_variables: Dict[str, Any] = {}\n\n    def merged_params(self, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:\n        p = dict(self.base_params)\n        if params:\n            p.update(params)\n        return p\n\n    def compute(self, df, params):  # pragma: no cover - abstract\n        raise NotImplementedError\n\n    def detect_on_bar(self, state, i):  # pragma: no cover - abstract\n        raise NotImplementedError\n\n    def build_candidate(self, *a, **k):  # pragma: no cover - abstract\n        raise NotImplementedError\n\n    # Minimal imitation of the inherited detect_signal(): evaluate the last closed bar,\n    # walking back up to `lookback` closed bars (missed-signal fix).\n    def detect_signal(self, df: pd.DataFrame, market: str, timeframe: str,\n                      params: Optional[Dict[str, Any]] = None, higher_frames=None,\n                      score_context=None, lookback: int = 3) -> Optional[Candidate]:\n        if len(df) < self.min_bars or market not in self.markets:\n            return None\n        p = self.merged_params(params)\n        state = self.compute(df, p)\n        n = len(df)\n        for i in range(n - 1, max(n - 1 - lookback, 0), -1):\n            ev = self.detect_on_bar(state, i)\n            if ev is None:\n                continue\n            c = self.build_candidate(state, i, ev, df, market, timeframe, p,\n                                     higher_frames, score_context)\n            if c is not None:\n                c.strategy_version = self.version\n                return c\n        return None\n"

ROOT = Path(__file__).resolve().parents[2]   # backend/tests/final/conftest.py -> backend
TMP = None

if (ROOT / "strategies" / "r16_gold_choch_30m.py").exists():
    # Standalone package: isolate imports and never write into the package.
    TMP = tempfile.TemporaryDirectory(prefix="forexmind_test_")
    atexit.register(TMP.cleanup)
    pkg = Path(TMP.name) / "forexmind_test_strategies"
    shutil.copytree(ROOT / "strategies", pkg,
                    ignore=shutil.ignore_patterns("__pycache__", "base.py", "__init__.py"))
    (pkg / "base.py").write_text(STUB)
    (pkg / "__init__.py").write_text("")
    sys.path.insert(0, TMP.name)
    PACKAGE = "forexmind_test_strategies"
    BACKEND = False
else:
    # Copied into <repo>/backend/tests/final/: use the real engine package.
    backend = ROOT
    sys.path.insert(0, str(backend))   # so the `app` package is importable
    PACKAGE = "app.strategies"
    BACKEND = True

importlib.import_module(PACKAGE)


def load_snippet(name):
    path = ROOT / (name + ".py")
    if not path.exists():
        return None
    if name == "__init__snippet":
        spec = importlib.util.spec_from_file_location(PACKAGE + ".__registration_test", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return vars(mod)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return vars(mod)
