"""v1 记录格式校验（见 docs/schema/v1.md）。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

SID_RE = re.compile(r"^([a-z0-9][a-z0-9-]*)/([a-z0-9][a-z0-9-]*)/([A-Za-z0-9._:-]+)$")
ROLES = {"user", "assistant", "tool", "system", "developer"}
SESSION_REQUIRED = (
    "v",
    "type",
    "sid",
    "app",
    "machine",
    "native_id",
    "title",
    "created_at",
    "updated_at",
    "mode",
    "visibility",
    "counts",
    "sha256",
)
MSG_REQUIRED = ("v", "type", "sid", "turn", "seq", "ts", "role", "text")
TOOL_REQUIRED = ("v", "type", "sid", "turn", "seq", "ts", "name")
EVENT_REQUIRED = ("v", "type", "sid", "seq", "ts", "event", "data")


def validate_lines(lines: Sequence[str], source: str = "<memory>") -> List[str]:
    errors: List[str] = []
    header: Optional[Dict[str, Any]] = None
    last_seq = 0
    last_turn = 0
    seen = 0

    for lineno, raw in enumerate(lines, 1):
        text = raw.strip()
        if not text:
            continue
        seen += 1
        try:
            record = json.loads(text)
        except json.JSONDecodeError as exc:
            errors.append("%s:%d: JSON 解析失败（%s）" % (source, lineno, exc.msg))
            continue
        if not isinstance(record, dict):
            errors.append("%s:%d: 记录必须是对象" % (source, lineno))
            continue
        if record.get("v") != 1:
            errors.append("%s:%d: v 必须是 1（实际 %r）" % (source, lineno, record.get("v")))

        kind = record.get("type")
        if seen == 1 and kind != "session":
            errors.append("%s:%d: 首行必须是 session（实际 %r）" % (source, lineno, kind))

        if kind == "session":
            if header is not None:
                errors.append("%s:%d: 出现第二个 session 行" % (source, lineno))
                continue
            header = record
            for key in SESSION_REQUIRED:
                if key not in record:
                    errors.append("%s:%d: session 缺少字段 %s" % (source, lineno, key))
            sid = record.get("sid")
            if isinstance(sid, str):
                matched = SID_RE.match(sid)
                if not matched:
                    errors.append("%s:%d: sid 格式应为 app/machine/native_id（实际 %r）" % (source, lineno, sid))
                else:
                    app, machine, native = matched.groups()
                    if app != record.get("app"):
                        errors.append("%s:%d: sid 的 app 段与 app 字段不一致" % (source, lineno))
                    if machine != record.get("machine"):
                        errors.append("%s:%d: sid 的 machine 段与 machine 字段不一致" % (source, lineno))
                    if native != record.get("native_id"):
                        errors.append("%s:%d: sid 的 native_id 段与 native_id 字段不一致" % (source, lineno))
            if record.get("mode") not in ("surface", "raw"):
                errors.append("%s:%d: mode 必须是 surface 或 raw" % (source, lineno))
            if record.get("visibility") not in ("private", "plain"):
                errors.append("%s:%d: visibility 必须是 private 或 plain" % (source, lineno))
            counts = record.get("counts")
            if not isinstance(counts, dict) or not all(
                isinstance(counts.get(key), int) for key in ("turns", "msgs", "tools")
            ):
                errors.append("%s:%d: counts 必须是 {turns,msgs,tools} 三个整数" % (source, lineno))

        elif kind in ("msg", "tool"):
            if header is not None and header.get("mode") == "raw":
                errors.append("%s:%d: raw 模式只应包含 event 记录（%s 非法）" % (source, lineno, kind))
            if header is None:
                errors.append("%s:%d: %s 出现在 session 行之前" % (source, lineno, kind))
            elif record.get("sid") != header.get("sid"):
                errors.append("%s:%d: sid 与首行不一致" % (source, lineno))
            required = MSG_REQUIRED if kind == "msg" else TOOL_REQUIRED
            for key in required:
                if key not in record:
                    errors.append("%s:%d: %s 缺少字段 %s" % (source, lineno, kind, key))

            seq = record.get("seq")
            turn = record.get("turn")
            if not isinstance(seq, int) or seq <= last_seq:
                errors.append("%s:%d: seq 必须严格递增（上一行 %d，本行 %r）" % (source, lineno, last_seq, seq))
            else:
                last_seq = seq
            if not isinstance(turn, int) or turn < last_turn:
                errors.append("%s:%d: turn 必须单调不减（上一行 %d，本行 %r）" % (source, lineno, last_turn, turn))
            elif isinstance(turn, int):
                last_turn = turn

            if kind == "msg":
                if record.get("role") not in ROLES:
                    errors.append("%s:%d: role 非法（%r）" % (source, lineno, record.get("role")))
                if header is not None and header.get("mode") == "surface" and record.get("role") in (
                    "system",
                    "developer",
                ):
                    errors.append("%s:%d: surface 模式不得包含 %s 消息" % (source, lineno, record.get("role")))
        elif kind == "event":
            if header is None:
                errors.append("%s:%d: event 出现在 session 行之前" % (source, lineno))
            elif header.get("mode") != "raw":
                errors.append("%s:%d: event 记录只能出现在 raw 模式" % (source, lineno))
            elif record.get("sid") != header.get("sid"):
                errors.append("%s:%d: sid 与首行不一致" % (source, lineno))
            for key in EVENT_REQUIRED:
                if key not in record:
                    errors.append("%s:%d: event 缺少字段 %s" % (source, lineno, key))
            seq = record.get("seq")
            if not isinstance(seq, int) or seq <= last_seq:
                errors.append("%s:%d: seq 必须严格递增（上一行 %d，本行 %r）" % (source, lineno, last_seq, seq))
            else:
                last_seq = seq
            if not isinstance(record.get("event"), str) or not record.get("event"):
                errors.append("%s:%d: event 必须是非空字符串" % (source, lineno))
        else:
            errors.append("%s:%d: 未知 type（%r）" % (source, lineno, kind))

    if seen == 0:
        errors.append("%s: 文件为空" % source)
    return errors


def validate_file(path: Path) -> List[str]:
    return validate_lines(path.read_text(encoding="utf-8-sig", errors="replace").split("\n"), str(path))
