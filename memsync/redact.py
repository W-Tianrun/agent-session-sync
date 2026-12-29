"""规则化脱敏。

规则放在 rules/redact.json，改规则不必改代码。
命中只上报规则 id 与次数，绝不打印命中的密钥原文。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

RULES_PATH = Path(__file__).resolve().parent / "rules" / "redact.json"
ALLOW_MARKER = "memsync:allow-secrets"


@dataclass(frozen=True)
class Rule:
    id: str
    pattern: str
    replacement: str
    severity: str  # block | warn
    description: str
    enabled: bool = True


@dataclass
class Hit:
    rule: str
    count: int
    severity: str
    description: str

    def as_dict(self) -> dict:
        return {
            "rule": self.rule,
            "count": self.count,
            "severity": self.severity,
            "description": self.description,
        }


def load_rules(path: Optional[Path] = None) -> List[Rule]:
    target = Path(path) if path else RULES_PATH
    payload = json.loads(target.read_text(encoding="utf-8"))
    rules: List[Rule] = []
    for raw in payload.get("rules", []):
        rules.append(
            Rule(
                id=raw["id"],
                pattern=raw["pattern"],
                replacement=raw.get("replacement", "[REDACTED]"),
                severity=raw.get("severity", "warn"),
                description=raw.get("description", ""),
                enabled=raw.get("enabled", True),
            )
        )
    return rules


def _compile(rule: Rule) -> "re.Pattern[str]":
    return re.compile(rule.pattern, re.MULTILINE)


def redact_text(
    text: str,
    rules: Sequence[Rule],
    allow_marker: str = ALLOW_MARKER,
) -> Tuple[str, List[Hit]]:
    """返回（脱敏后的文本, 命中列表）；含 allow_marker 的行整行跳过。"""
    if not text:
        return text, []

    lines = text.split("\n")
    placeholders: Dict[str, str] = {}
    for index, line in enumerate(lines):
        if allow_marker in line:
            key = "\x00ALLOW%d\x00" % index
            placeholders[key] = line
            lines[index] = key
    working = "\n".join(lines)

    counts: Dict[str, int] = {}
    for rule in rules:
        if not rule.enabled:
            continue
        rx = _compile(rule)
        found = len(rx.findall(working))
        if not found:
            continue
        working = rx.sub(rule.replacement, working)
        counts[rule.id] = counts.get(rule.id, 0) + found

    for key, line in placeholders.items():
        working = working.replace(key, line)

    by_id = {rule.id: rule for rule in rules}
    hits = [
        Hit(rule=rid, count=count, severity=by_id[rid].severity, description=by_id[rid].description)
        for rid, count in counts.items()
    ]
    hits.sort(key=lambda hit: (hit.severity != "block", hit.rule))
    return working, hits


def has_blocking(hits: Iterable[Hit]) -> bool:
    return any(hit.severity == "block" for hit in hits)


def redact_file(path: Path, rules: Sequence[Rule]) -> Tuple[str, str, List[Hit]]:
    original = path.read_text(encoding="utf-8-sig", errors="replace")
    redacted, hits = redact_text(original, rules)
    return original, redacted, hits


def changed_lines(original: str, redacted: str, limit: int = 6) -> List[Tuple[int, str]]:
    """给 dry-run 用的预览：只对行数未变的文件，列出被改写的行（已脱敏）。"""
    before = original.split("\n")
    after = redacted.split("\n")
    if len(before) != len(after):
        return []
    out: List[Tuple[int, str]] = []
    for index, (left, right) in enumerate(zip(before, after), 1):
        if left == right:
            continue
        snippet = right.strip()
        if len(snippet) > 160:
            snippet = snippet[:157] + "..."
        out.append((index, snippet))
        if len(out) >= limit:
            break
    return out