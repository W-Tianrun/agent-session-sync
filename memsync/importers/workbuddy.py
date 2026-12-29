"""WorkBuddy 导出器：`~/.workbuddy` → memsync staging。

数据来源（全部只读）：
- `~/.workbuddy/workbuddy.db` 的 `sessions` 表：标题 / cwd / 创建更新时间
- `~/.workbuddy/projects/<cwd>/<session-id>.jsonl`：逐条事件

事件类型（实测）：`session-meta`、`message`（role=user/assistant，content 块为
`input_text`/`output_text`）、`reasoning`、`function_call`、`function_call_result`、
`ai-title`、`file-history-snapshot`。surface 只保留消息与工具调用，reasoning 跳过。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..hostinfo import machine_id
from ..push import dump_records

APP = "workbuddy"


def _connect(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect("file:%s?mode=ro&immutable=1" % db_path.as_posix(), uri=True)


def read_sessions(root: Path) -> List[Dict[str, Any]]:
    """从 SQLite 读会话元数据（只读、immutable 避免和运行中的应用抢锁）。"""
    db = root / "workbuddy.db"
    if not db.is_file():
        return []
    conn = _connect(db)
    try:
        cur = conn.cursor()
        rows = cur.execute(
            "select id, coalesce(custom_title, title, ''), coalesce(cwd, ''), "
            "created_at, updated_at from sessions where deleted_at is null"
        ).fetchall()
    finally:
        conn.close()
    out = []
    for sid, title, cwd, created_at, updated_at in rows:
        out.append(
            {
                "id": str(sid),
                "title": str(title or ""),
                "cwd": str(cwd or ""),
                "created_at": int(created_at or 0),
                "updated_at": int(updated_at or 0),
            }
        )
    return out


def find_transcript(root: Path, session_id: str) -> Optional[Path]:
    for candidate in (root / "projects").glob("*/*.jsonl"):
        if candidate.stem == session_id:
            return candidate
    return None


def read_records(path: Path) -> List[Dict[str, Any]]:
    records = []
    for line in path.read_text(encoding="utf-8-sig", errors="replace").split("\n"):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return records


def _blocks_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: List[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") in ("input_text", "output_text", "text"):
            parts.append(str(block.get("text") or ""))
    return "\n".join(part for part in parts if part).strip()


def _ms_to_iso(value: int) -> str:
    import datetime

    if not value:
        value = 0
    if value > 10**12:
        pass
    elif value > 10**9:
        value *= 1000
    return datetime.datetime.fromtimestamp(value / 1000, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _pick_title(records: Iterable[Dict[str, Any]], fallback: str) -> str:
    title = fallback
    for record in records:
        if record.get("type") == "ai-title" and record.get("aiTitle"):
            title = str(record["aiTitle"])
    return title


def convert(
    session: Dict[str, Any],
    records: List[Dict[str, Any]],
    visibility: str = "private",
    machine: Optional[str] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, int]]:
    """把 WorkBuddy 的事件流映射成 memsync v1 的 session 头 + msg/tool 记录。"""
    sid = "%s/%s/%s" % (APP, machine or machine_id(), session["id"])
    payload: List[Dict[str, Any]] = []
    turn = 0
    seq = 0
    msgs = 0
    tools = 0
    pending: Dict[str, Dict[str, Any]] = {}
    last_time = session.get("updated_at") or 0

    for record in records:
        kind = record.get("type")
        stamp = int(record.get("timestamp") or 0)
        if stamp:
            last_time = max(last_time, stamp)
        if kind == "message":
            role = str(record.get("role") or "")
            text = _blocks_text(record.get("content"))
            if not text or role not in ("user", "assistant"):
                continue
            if role == "user":
                turn += 1
            seq += 1
            payload.append(
                {
                    "v": 1,
                    "type": "msg",
                    "sid": sid,
                    "turn": max(turn, 1),
                    "seq": seq,
                    "ts": _ms_to_iso(stamp),
                    "role": role,
                    "text": text,
                }
            )
            msgs += 1
        elif kind == "function_call":
            seq += 1
            entry = {
                "v": 1,
                "type": "tool",
                "sid": sid,
                "turn": max(turn, 1),
                "seq": seq,
                "ts": _ms_to_iso(stamp),
                "name": str(record.get("name") or "tool"),
                "args": str(record.get("arguments") or ""),
            }
            payload.append(entry)
            call_id = str(record.get("callId") or "")
            if call_id:
                pending[call_id] = entry
            tools += 1
        elif kind == "function_call_result":
            target = pending.get(str(record.get("callId") or ""))
            output = record.get("output")
            text = ""
            if isinstance(output, dict):
                text = str(output.get("text") or "")
            elif isinstance(output, str):
                text = output
            status = str(record.get("status") or "")
            if target is not None:
                target["result"] = text
                target["ok"] = status in ("success", "ok", "completed", "")
            else:
                seq += 1
                payload.append(
                    {
                        "v": 1,
                        "type": "tool",
                        "sid": sid,
                        "turn": max(turn, 1),
                        "seq": seq,
                        "ts": _ms_to_iso(stamp),
                        "name": str(record.get("name") or "tool"),
                        "result": text,
                        "ok": status in ("success", "ok", "completed", ""),
                    }
                )
                tools += 1

    header = {
        "v": 1,
        "type": "session",
        "sid": sid,
        "app": APP,
        "machine": machine or machine_id(),
        "native_id": session["id"],
        "title": _pick_title(records, str(session.get("title") or "")),
        "created_at": _ms_to_iso(int(session.get("created_at") or 0)),
        "updated_at": _ms_to_iso(last_time),
        "cwd": session.get("cwd") or None,
        "parent_sid": None,
        "mode": "surface",
        "visibility": "plain" if visibility == "plain" else "private",
        "counts": {"turns": turn, "msgs": msgs, "tools": tools},
        "topics": [],
        "files": [],
        "redactions": [],
        "sha256": "",
    }
    return header, payload, header["counts"]


def to_staging(
    header: Dict[str, Any],
    payload: List[Dict[str, Any]],
    staging: Path,
) -> Dict[str, Any]:
    """写 staging 的 JSONL + sidecar（与 DSH 插件同构）。"""
    draft = dump_records([header, *payload])
    digest = hashlib.sha256(draft.encode("utf-8")).hexdigest()
    header["sha256"] = digest
    text = dump_records([header, *payload])

    created = str(header.get("created_at") or "")[:10]
    year, month = (created[:4] or "0000"), (created[5:7] or "00")
    base = header["native_id"]
    target = staging / APP / header["machine"] / year / month
    target.mkdir(parents=True, exist_ok=True)
    stem = "%s.%s.%s" % (base, header["mode"], header["visibility"])
    (target / (stem + ".jsonl")).write_text(text, encoding="utf-8", newline="\n")

    suffix = "plain.jsonl" if header["visibility"] == "plain" else "jsonl.age"
    index_line = {
        "sid": header["sid"],
        "app": APP,
        "machine": header["machine"],
        "title": header["title"],
        "created_at": header["created_at"],
        "updated_at": header["updated_at"],
        "mode": header["mode"],
        "visibility": header["visibility"],
        "counts": header["counts"],
        "topics": [],
        "path": "data/%s-%s/sessions/%s/%s/%s.%s.%s"
        % (header["machine"], APP, year, month, base, header["mode"], suffix),
        "bytes": len(text.encode("utf-8")),
        "sha256": digest,
    }
    (target / (stem + ".index.json")).write_text(
        json.dumps(index_line, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return index_line