"""最小 MCP server（stdio，只读检索）。

协议：JSON-RPC 2.0，一行一个 JSON（MCP 的 stdio 传输）。
能力：tools/list、tools/call、initialize、ping。

三个工具：
- memory_search：只读索引（标题/主题/时间），返回候选会话 + 指针
- memory_recall：按 sid 取正文（需要就解密），返回指定 turn ±window 的消息
- memory_status：仓库/索引/同步状态

不依赖第三方包；不提供写操作（push 仍由人显式触发）。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import __version__
from .digest import read_digest
from .push import age_binary, age_key, repo_root

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

MAX_RECALL_CHARS = 2000
MAX_RECALL_WINDOW = 5

# DSH 会在用户消息里注入 <system-reminder> 样板；检索时去掉，只留用户真正说的话
REMINDER_RX = re.compile(r"<system-reminder[^>]*>.*?</system-reminder>\s*", re.S)


# ---------- 索引 ----------


def _shards(repo: Path) -> List[Path]:
    return sorted((repo / "data").glob("*/index.jsonl"))


def load_index(repo: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for shard in _shards(repo):
        for line in shard.read_text(encoding="utf-8-sig").split("\n"):
            if not line.strip():
                continue
            row = json.loads(line)
            row["_shard"] = str(shard.relative_to(repo))
            rows.append(row)
    return rows


def _haystack(row: Dict[str, Any]) -> str:
    parts = [str(row.get("title") or ""), str(row.get("sid") or "")]
    parts.extend(str(topic) for topic in (row.get("topics") or []))
    return " ".join(parts).lower()


def search(
    repo: Path,
    query: str = "",
    app: Optional[str] = None,
    machine: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    needle = (query or "").strip().lower()
    tokens = [token for token in needle.split() if token]
    scored: List[Tuple[int, Dict[str, Any]]] = []
    for row in load_index(repo):
        if app and str(row.get("app")) != app:
            continue
        if machine and str(row.get("machine")) != machine:
            continue
        stamp = str(row.get("updated_at") or row.get("created_at") or "")
        if since and stamp < since:
            continue
        if until and stamp > until:
            continue
        if needle:
            hay = _haystack(row)
            score = 10 if needle in hay else 0
            score += sum(1 for token in tokens if token in hay)
            if score == 0:
                continue
        else:
            score = 0
        scored.append((score, row))
    scored.sort(key=lambda item: (item[0], str(item[1].get("updated_at") or "")), reverse=True)
    out = []
    for score, row in scored[: max(1, min(int(limit), 50))]:
        out.append(
            {
                "sid": row.get("sid"),
                "app": row.get("app"),
                "machine": row.get("machine"),
                "title": row.get("title"),
                "mode": row.get("mode"),
                "visibility": row.get("visibility"),
                "updated_at": row.get("updated_at"),
                "counts": row.get("counts"),
                "pointer": "%s#turn1" % row.get("path"),
                "score": score,
            }
        )
    return out


# ---------- 正文 ----------


def _read_body(repo: Path, row: Dict[str, Any]) -> str:
    rel = str(row.get("path") or "")
    path = repo / rel
    if not path.is_file():
        raise ValueError("正文文件不存在：%s（先 memsync pull？）" % rel)
    if str(row.get("visibility")) == "plain" or path.name.endswith(".plain.jsonl"):
        return path.read_text(encoding="utf-8-sig")
    age = age_binary()
    key = age_key()
    if not age or not key:
        raise ValueError("缺少 age 可执行文件或私钥，无法解密：%s" % rel)
    proc = subprocess.run(
        [age, "-d", "-i", str(key), str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise ValueError(proc.stderr.strip() or "解密失败")
    return proc.stdout


def _clean(text: str) -> str:
    stripped = REMINDER_RX.sub("", text or "")
    for tag in ("<user_query>", "</user_query>"):
        stripped = stripped.replace(tag, "")
    return stripped.strip()


def _trim(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "…[truncated %d chars]" % (len(text) - limit)


MAX_TIMELINE_LINES = 60
MAX_TIMELINE_CHARS = 4000


def _oneline(text: str, limit: int) -> str:
    """把多行压成一行并限长，时间线一行一条。"""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def _blocks_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: List[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            parts.append(str(block.get("text") or ""))
        elif kind == "image":
            parts.append("[image]")
        elif kind == "file":
            parts.append("[file: %s]" % ((block.get("attachment") or {}).get("name") or "?"))
    return "\n".join(parts).strip()


def _raw_timeline(
    row: Dict[str, Any],
    body: str,
    sid: str,
    turn: Optional[int],
    window: int,
    max_chars: int,
) -> Dict[str, Any]:
    """raw 会话不按消息抽，改成“每步一行”的时间线，供 Agent 先鸟瞰。"""
    events = [json.loads(line) for line in body.split("\n") if line.strip()]
    payload = events[1:]
    turn_numbers = [
        int((event.get("data") or {}).get("turn"))
        for event in payload
        if event.get("event") == "turn/start" and isinstance((event.get("data") or {}).get("turn"), int)
    ]
    anchor_turn = int(turn) if turn is not None else (turn_numbers[-1] if turn_numbers else 1)
    window = max(0, min(int(window), MAX_RECALL_WINDOW))
    low, high = max(1, anchor_turn - window), anchor_turn + window

    lines: List[str] = []
    current = 0
    first_seq: Optional[int] = None
    last_seq: Optional[int] = None
    for event in payload:
        data = event.get("data") or {}
        name = str(event.get("event"))
        if name == "turn/start" and isinstance(data.get("turn"), int):
            current = int(data["turn"])
        if current and not (low <= current <= high):
            continue
        seq = event.get("seq")
        if isinstance(seq, int):
            first_seq = seq if first_seq is None else first_seq
            last_seq = seq
        if name == "turn/start":
            lines.append("## turn %s" % data.get("turn"))
        elif name == "turn/end":
            lines.append("## turn %s end (%s)" % (data.get("turn"), (data.get("reason") or {}).get("kind")))
        elif name == "step/start":
            lines.append("-- step %s" % data.get("step"))
        elif name == "user/message":
            body = _clean(_blocks_text(data.get("content")))
            if body:
                lines.append("[user] %s" % _oneline(body, min(max_chars, 400)))
        elif name == "assistant/message":
            usage = data.get("usage") or {}
            total = 0
            if isinstance(usage, dict):
                total = int(usage.get("inputTokens") or 0) + int(usage.get("outputTokens") or 0)
            suffix = " (%d tok)" % total if total else ""
            body = _clean(_blocks_text(data.get("content")))
            if body:
                lines.append("[assistant] %s%s" % (_oneline(body, min(max_chars, 400)), suffix))
        elif name == "tool/call":
            lines.append("[tool:%s] %s" % (data.get("name"), _oneline(str(data.get("arguments") or ""), 160)))
        elif name == "tool/result":
            message = data.get("message") or {}
            mark = " err" if message.get("isError") else ""
            lines.append(
                "[result%s] %s" % (mark, _oneline(_clean(_blocks_text(message.get("content"))), 160))
            )
        elif name == "assistant/attempt":
            lines.append("[retry]")

    truncated = False
    if len(lines) > MAX_TIMELINE_LINES:
        lines = lines[:MAX_TIMELINE_LINES]
        truncated = True

    pointer = (
        "%s#seq%d-%d" % (row.get("path"), first_seq, last_seq)
        if first_seq is not None and last_seq is not None
        else "%s#turn%d-%d" % (row.get("path"), low, high)
    )
    rendered = "\n".join(lines) if lines else "（该窗口内没有可显示的事件）"
    if len(rendered) > MAX_TIMELINE_CHARS:
        rendered = rendered[:MAX_TIMELINE_CHARS] + "\n…[truncated %d chars]" % (
            len(rendered) - MAX_TIMELINE_CHARS
        )
        truncated = True

    return {
        "sid": sid,
        "title": row.get("title"),
        "mode": "raw",
        "turn": anchor_turn,
        "window": window,
        "turns": {
            "count": len(turn_numbers),
            "first": turn_numbers[0] if turn_numbers else None,
            "last": turn_numbers[-1] if turn_numbers else None,
        },
        "pointer": pointer,
        "lines": len(lines),
        "truncated": truncated,
        "text": rendered,
    }


def recall(
    repo: Path,
    sid: str,
    turn: Optional[int] = None,
    window: int = 1,
    max_chars: int = MAX_RECALL_CHARS,
    mode: str = "surface",
) -> Dict[str, Any]:
    candidates = [item for item in load_index(repo) if item.get("sid") == sid]
    if not candidates:
        raise ValueError("索引里找不到 sid：%s（先 memsync pull？）" % sid)
    row = next((item for item in candidates if item.get("mode") == mode), candidates[0])
    body = _read_body(repo, row)
    if str(row.get("mode")) == "raw":
        return _raw_timeline(row, body, sid, turn, window, max_chars)

    records = [json.loads(line) for line in body.split("\n") if line.strip()]
    header, payload = records[0], records[1:]
    user_turns = sorted({int(r.get("turn") or 0) for r in payload if r.get("role") == "user"})
    if turn is None:
        turn = user_turns[-1] if user_turns else 1
    turn = int(turn)
    window = max(0, min(int(window), MAX_RECALL_WINDOW))
    low, high = max(1, turn - window), turn + window

    lines: List[str] = []
    picked = [r for r in payload if low <= int(r.get("turn") or 0) <= high]
    for record in picked:
        if record.get("type") == "msg":
            role = record.get("role")
            body = _clean(str(record.get("text") or ""))
            if body:
                lines.append("[%s] %s" % (role, _trim(body, max_chars)))
        elif record.get("type") == "tool":
            body = _trim(str(record.get("result") or record.get("args") or ""), max_chars)
            lines.append("[tool:%s] %s" % (record.get("name"), body))

    return {
        "sid": sid,
        "title": row.get("title"),
        "turn": turn,
        "window": window,
        "turns": {
            "count": len(user_turns),
            "first": user_turns[0] if user_turns else None,
            "last": user_turns[-1] if user_turns else None,
        },
        "pointer": "%s#turn%d-%d" % (row.get("path"), low, high),
        "text": "\n".join(lines) if lines else "（该窗口内没有可见消息）",
    }


# ---------- 状态 ----------


def _git(repo: Path, *args: str) -> Optional[str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def status(repo: Path) -> Dict[str, Any]:
    rows = load_index(repo)
    per_machine: Dict[str, int] = {}
    for row in rows:
        key = "%s-%s" % (row.get("machine"), row.get("app"))
        per_machine[key] = per_machine.get(key, 0) + 1
    behind = _git(repo, "rev-list", "--count", "HEAD..@{u}")
    return {
        "repo": str(repo),
        "sessions": len(rows),
        "per_folder": per_machine,
        "last_commit": _git(repo, "log", "-1", "--format=%h %cI %s"),
        "dirty": bool(_git(repo, "status", "--porcelain")),
        "behind_upstream": int(behind) if behind and behind.isdigit() else None,
    }


# ---------- MCP 协议 ----------


def tool_definitions() -> List[Dict[str, Any]]:
    return [
        {
            "name": "memory_search",
            "description": (
                "Search the synced session index across machines and agents: titles, topics and times. "
                "Returns candidate sessions with a sid and a pointer to the transcript. "
                "It reads only the plaintext index; call memory_recall to read messages."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keywords; empty lists recent sessions."},
                    "app": {"type": "string", "description": "Filter by app id, e.g. dsh."},
                    "machine": {"type": "string", "description": "Filter by machine id."},
                    "since": {"type": "string", "description": "Inclusive ISO date lower bound on updated_at."},
                    "until": {"type": "string", "description": "Inclusive ISO date upper bound on updated_at."},
                    "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "memory_recall",
            "description": (
                "Read one session around a turn: decrypt if needed and return the visible messages of "
                "turns [turn-window, turn+window], each trimmed. Returns a pointer like path#turn3-5. "
                "It never returns the whole transcript; widen window or read the file for more."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sid": {"type": "string", "description": "Session id from memory_search."},
                    "turn": {"type": "integer", "description": "Anchor turn; defaults to the last user turn."},
                    "window": {"type": "integer", "default": 1, "minimum": 0, "maximum": 5},
                    "max_chars": {"type": "integer", "default": 2000, "minimum": 200, "maximum": 8000},
                    "mode": {
                        "type": "string",
                        "enum": ["surface", "raw"],
                        "description": "surface reads the visible transcript (default); raw returns a step-by-step timeline of the full event log.",
                    },
                },
                "required": ["sid"],
                "additionalProperties": False,
            },
        },
        {
            "name": "memory_digest",
            "description": (
                "Read the one-line-per-session digest entries (plaintext metadata) for a month and/or a keyword. Cheaper than recall when you only need to locate sessions."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "month": {"type": "string", "description": "Month filter, e.g. 2026-12."},
                    "query": {"type": "string", "description": "Substring filter on the entry line."},
                    "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 200},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "memory_status",
            "description": (
                "Report how much is synced: session count per machine-agent folder, the last commit, "
                "whether the working tree is dirty, and how many commits behind upstream."
            ),
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    ]


def _call_tool(name: str, args: Dict[str, Any]) -> str:
    repo = repo_root(None)
    if name == "memory_search":
        return json.dumps(search(repo, **args), ensure_ascii=False, indent=1)
    if name == "memory_recall":
        return json.dumps(recall(repo, **args), ensure_ascii=False, indent=1)
    if name == "memory_digest":
        return json.dumps(read_digest(repo, **args), ensure_ascii=False, indent=1)
    if name == "memory_status":
        return json.dumps(status(repo), ensure_ascii=False, indent=1)
    raise ValueError("未知工具：%s" % name)


def handle(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    method = message.get("method")
    request_id = message.get("id")

    if method == "initialize":
        requested = ((message.get("params") or {}).get("protocolVersion") or "")
        version = requested if requested in SUPPORTED_VERSIONS else PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "memsync", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": tool_definitions()}}

    if method == "tools/call":
        params = message.get("params") or {}
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        try:
            text = _call_tool(name, args)
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": False},
            }
        except Exception as exc:  # 工具失败返回 isError，不炸掉连接
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            }

    if isinstance(method, str) and method.startswith("notifications/"):
        return None

    if method is None:
        return None

    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": -32601, "message": "method not found: %s" % method},
    }


def _write(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main(argv: Optional[Sequence[str]] = None) -> int:
    # MCP 的 stdio 传输规定 UTF-8；Windows 的管道默认可能是 GBK，必须显式设置。
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        response = handle(message)
        if response is not None:
            _write(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())