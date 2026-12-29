"""摘要层：从索引分片确定性地生成「每会话一行」的摘要，以及合并视图。

- 分片：`data/digest/shards/<machine>-<app>/<yyyy-mm>.md`（每个机器-应用独占，避免冲突）
- 合并：`data/digest/INDEX.md`（`rebuild` 生成，按时间倒序，不要手改）
- 只放元数据：时间 / 应用 / 机器 / 标题 / 计数 / 模式 / 可见性 / 指针，不含正文
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

DIGEST_DIR = Path("data") / "digest"


def _month(row: Dict[str, Any]) -> str:
    stamp = str(row.get("updated_at") or row.get("created_at") or "")
    return stamp[:7] if len(stamp) >= 7 else "unknown"


def _counts(row: Dict[str, Any]) -> str:
    counts = row.get("counts") or {}
    return "%d 轮 / %d 消息 / %d 工具" % (
        int(counts.get("turns") or 0),
        int(counts.get("msgs") or 0),
        int(counts.get("tools") or 0),
    )


def entry_line(row: Dict[str, Any]) -> str:
    """一行摘要，确定性、可 grep。"""
    stamp = str(row.get("updated_at") or row.get("created_at") or "")
    date = stamp[:10] if len(stamp) >= 10 else "unknown"
    title = str(row.get("title") or "（无标题）").replace("`", "'")
    path = str(row.get("path") or "")
    return "- %s · %s · %s · %s — %s · %s/%s · `%s#turn1`" % (
        date,
        row.get("app"),
        row.get("machine"),
        title,
        _counts(row),
        row.get("mode"),
        row.get("visibility"),
        path,
    )


def load_rows(repo: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for shard in sorted((repo / "data").glob("*/index.jsonl")):
        for line in shard.read_text(encoding="utf-8-sig").split("\n"):
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _group(rows: Iterable[Dict[str, Any]]) -> Dict[Tuple[str, str, str], List[Dict[str, Any]]]:
    groups: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    for row in rows:
        key = (str(row.get("machine")), str(row.get("app")), _month(row))
        groups.setdefault(key, []).append(row)
    for bucket in groups.values():
        bucket.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return groups


def rebuild(repo: Path) -> Dict[str, Any]:
    """重建摘要分片与合并视图；返回写入/删除的文件数。"""
    rows = load_rows(repo)
    groups = _group(rows)
    digest_root = repo / DIGEST_DIR
    shard_root = digest_root / "shards"
    shard_root.mkdir(parents=True, exist_ok=True)

    wanted: Dict[Path, str] = {}
    for (machine, app, month), bucket in groups.items():
        name = "%s-%s" % (machine, app)
        body = ["# %s · %s" % (name, month), ""]
        body.extend(entry_line(row) for row in bucket)
        wanted[shard_root / name / (month + ".md")] = "\n".join(body) + "\n"

    written = 0
    removed = 0
    for path, text in wanted.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.read_text(encoding="utf-8-sig") == text:
            continue
        path.write_text(text, encoding="utf-8", newline="\n")
        written += 1
    for existing in sorted(shard_root.glob("*/*.md")):
        if existing not in wanted:
            existing.unlink()
            removed += 1

    # 合并视图：按月分组，月内按时间倒序
    by_month: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        by_month.setdefault(_month(row), []).append(row)
    lines = [
        "# 记忆摘要索引",
        "",
        "> 由 `memsync rebuild` 从索引分片确定性生成；不要手改。只含元数据，不含正文。",
        "",
    ]
    for month in sorted(by_month, reverse=True):
        lines.append("## %s" % month)
        lines.append("")
        for row in sorted(by_month[month], key=lambda item: str(item.get("updated_at") or ""), reverse=True):
            lines.append(entry_line(row))
        lines.append("")

    index_path = digest_root / "INDEX.md"
    index_text = "\n".join(lines).rstrip("\n") + "\n"
    if not (index_path.is_file() and index_path.read_text(encoding="utf-8-sig") == index_text):
        index_path.write_text(index_text, encoding="utf-8", newline="\n")
        written += 1

    return {
        "sessions": len(rows),
        "shards": len(wanted),
        "written": written,
        "removed": removed,
        "index": str(index_path.relative_to(repo)),
    }


def read_digest(
    repo: Path,
    month: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 50,
) -> List[str]:
    """读摘要分片里的条目行；month 形如 2026-12，query 为子串匹配。"""
    shard_root = repo / DIGEST_DIR / "shards"
    needle = (query or "").strip().lower()
    lines: List[str] = []
    for path in sorted(shard_root.glob("*/*.md")):
        if month and month not in path.name:
            continue
        for line in path.read_text(encoding="utf-8-sig").split("\n"):
            if not line.startswith("- "):
                continue
            if needle and needle not in line.lower():
                continue
            lines.append(line)
    lines.sort(reverse=True)
    return lines[: max(1, min(int(limit), 200))]