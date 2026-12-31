"""Load account_profiles.yaml. Uses PyYAML when installed; otherwise a small parser for this file's subset."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple


def _strip_comment(line: str) -> str:
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote and (i == 0 or line[i - 1] != "\\"):
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


def _scalar(s: str) -> Any:
    s = s.strip()
    if s.startswith("[") or s.startswith('"'):
        return json.loads(s)
    if s.startswith("'") and s.endswith("'"):
        return s[1:-1]
    if s in ("null", "Null", "NULL", "~", ""):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if re.fullmatch(r"[-+]?\d+", s):
        return int(s)
    if re.fullmatch(r"[-+]?(?:\d+\.\d*|\.\d+)(?:[eE][-+]?\d+)?", s):
        return float(s)
    return s


def _parse_subset(text: str) -> Dict[str, Any]:
    lines: List[Tuple[int, str]] = []
    for raw in text.splitlines():
        line = _strip_comment(raw).rstrip()
        if line.strip():
            lines.append((len(line) - len(line.lstrip(" ")), line.strip()))
    pos = 0

    def parse(indent: int) -> Any:
        nonlocal pos
        if lines[pos][1].startswith("- "):
            out_l: List[Any] = []
            while pos < len(lines) and lines[pos][0] == indent and lines[pos][1].startswith("- "):
                out_l.append(_scalar(lines[pos][1][2:]))
                pos += 1
            return out_l
        out: Dict[str, Any] = {}
        while pos < len(lines) and lines[pos][0] == indent:
            content = lines[pos][1]
            if content.startswith("- ") or ":" not in content:
                raise ValueError(f"unsupported config line: {content}")
            key, rest = content.split(":", 1)
            key = key.strip()
            if key in out:
                raise ValueError(f"duplicate config key: {key}")
            pos += 1
            if rest.strip():
                out[key] = _scalar(rest)
            elif pos < len(lines) and lines[pos][0] > indent:
                out[key] = parse(lines[pos][0])
            else:
                out[key] = None
        return out

    if not lines:
        return {}
    result = parse(lines[0][0])
    if pos != len(lines):
        raise ValueError(f"unsupported config indentation near: {lines[pos][1]}")
    return result


def load_account_profiles(path: str | Path) -> Dict[str, Any]:
    text = Path(path).read_text()
    try:
        import yaml  # type: ignore
    except ImportError:
        return _parse_subset(text)
    return yaml.safe_load(text)
