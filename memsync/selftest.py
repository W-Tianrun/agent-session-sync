"""M0 自检。用法：`cd skill && python -m memsync.selftest`"""

from __future__ import annotations

from pathlib import Path

from .redact import load_rules, redact_text
from .schema import validate_lines

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _mcp_checks() -> str:
    """用临时仓库验证 MCP 的检索函数与协议外壳。"""
    import json as _json
    import tempfile

    from . import mcp_server

    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        folder = repo / "data" / "demo-pc-dsh"
        (folder / "sessions" / "2026" / "12").mkdir(parents=True)
        rel = "data/demo-pc-dsh/sessions/2026/12/s1.surface.plain.jsonl"
        header = {
            "v": 1, "type": "session", "sid": "dsh/demo-pc/s1", "app": "dsh",
            "machine": "demo-pc", "native_id": "s1", "title": "代理证书排查",
            "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-02T00:00:00Z",
            "mode": "surface", "visibility": "plain", "cwd": None, "parent_sid": None,
            "counts": {"turns": 2, "msgs": 3, "tools": 0}, "topics": ["proxy"],
            "files": [], "redactions": [], "sha256": "x",
        }
        rows = [
            header,
            {"v": 1, "type": "msg", "sid": "dsh/demo-pc/s1", "turn": 1, "seq": 1,
             "ts": "2026-12-01T00:00:01Z", "role": "user", "text": "代理证书怎么修的"},
            {"v": 1, "type": "msg", "sid": "dsh/demo-pc/s1", "turn": 1, "seq": 2,
             "ts": "2026-12-01T00:00:02Z", "role": "assistant", "text": "换成 SSH over 443"},
            {"v": 1, "type": "msg", "sid": "dsh/demo-pc/s1", "turn": 2, "seq": 3,
             "ts": "2026-12-01T00:00:03Z", "role": "user", "text": "还有别的吗"},
        ]
        (repo / rel).write_text("\n".join(_json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                                encoding="utf-8")
        index = {
            "sid": "dsh/demo-pc/s1", "app": "dsh", "machine": "demo-pc", "title": "代理证书排查",
            "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-02T00:00:00Z",
            "mode": "surface", "visibility": "plain", "counts": {"turns": 2, "msgs": 3, "tools": 0},
            "topics": ["proxy"], "path": rel, "bytes": 1, "sha256": "x",
        }
        (folder / "index.jsonl").write_text(_json.dumps(index, ensure_ascii=False) + "\n", encoding="utf-8")

        hits = mcp_server.search(repo, "代理")
        _check(len(hits) == 1 and hits[0]["sid"] == "dsh/demo-pc/s1", "search 未命中")
        _check(len(mcp_server.search(repo, "proxy")) == 1, "search 未按 topics 命中")
        _check(mcp_server.search(repo, "不存在") == [], "search 命中过多")

        got = mcp_server.recall(repo, "dsh/demo-pc/s1", turn=1, window=0)
        _check("代理证书怎么修的" in got["text"] and "SSH over 443" in got["text"], "recall 缺消息")
        _check("还有别的吗" not in got["text"], "recall 窗口越界")
        _check(got["pointer"].endswith("#turn1-1"), "recall 指针不对")

        info = mcp_server.status(repo)
        _check(info["sessions"] == 1, "status 会话数不对")

        init = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                  "params": {"protocolVersion": "2025-06-18"}})
        _check(init["result"]["capabilities"]["tools"] == {}, "initialize 能力不对")
        listing = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = sorted(tool["name"] for tool in listing["result"]["tools"])
        _check(
            {"memory_search", "memory_recall", "memory_status", "memory_digest"}.issubset(set(names)),
            "工具清单不对：%s" % names,
        )

        raw_rel = "data/demo-pc-dsh/sessions/2026/12/s2.raw.plain.jsonl"
        raw_header = dict(header)
        raw_header.update({"sid": "dsh/demo-pc/s2", "native_id": "s2", "mode": "raw", "title": "raw 示例",
                           "counts": {"turns": 1, "msgs": 1, "tools": 1}})
        raw_events = [
            {"v": 1, "type": "event", "sid": "dsh/demo-pc/s2", "seq": 1, "ts": "2026-12-01T00:00:00Z",
             "event": "turn/start", "data": {"turn": 1}},
            {"v": 1, "type": "event", "sid": "dsh/demo-pc/s2", "seq": 2, "ts": "2026-12-01T00:00:01Z",
             "event": "user/message", "data": {"role": "user", "content": [{"type": "text", "text": "跑一下测试"}]}},
            {"v": 1, "type": "event", "sid": "dsh/demo-pc/s2", "seq": 3, "ts": "2026-12-01T00:00:02Z",
             "event": "tool/call", "data": {"turn": 1, "step": 1, "callId": "c1", "name": "pwsh",
                                            "arguments": "{\"command\":\"pytest\"}"}},
            {"v": 1, "type": "event", "sid": "dsh/demo-pc/s2", "seq": 4, "ts": "2026-12-01T00:00:03Z",
             "event": "tool/result", "data": {"turn": 1, "step": 1,
                                              "message": {"role": "tool", "toolCallId": "c1",
                                                          "content": [{"type": "text", "text": "3 passed"}]}}},
            {"v": 1, "type": "event", "sid": "dsh/demo-pc/s2", "seq": 5, "ts": "2026-12-01T00:00:04Z",
             "event": "turn/end", "data": {"turn": 1, "reason": {"kind": "completed"}}},
        ]
        (repo / raw_rel).write_text(
            "\n".join([_json.dumps(r, ensure_ascii=False) for r in [raw_header] + raw_events]) + "\n",
            encoding="utf-8")
        raw_index = {
            "sid": "dsh/demo-pc/s2", "app": "dsh", "machine": "demo-pc", "title": "raw 示例",
            "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-02T00:00:00Z",
            "mode": "raw", "visibility": "plain", "counts": {"turns": 1, "msgs": 1, "tools": 1},
            "topics": [], "path": raw_rel, "bytes": 1, "sha256": "x",
        }
        with (folder / "index.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(_json.dumps(raw_index, ensure_ascii=False) + "\n")

        raw_out = mcp_server.recall(repo, "dsh/demo-pc/s2", turn=1, window=0)
        _check(raw_out["mode"] == "raw", "raw 未走时间线")
        _check("tool:pwsh" in raw_out["text"], "raw 时间线缺工具行：%s" % raw_out["text"])
        _check("3 passed" in raw_out["text"], "raw 时间线缺结果")
        _check(raw_out["pointer"].startswith("data/demo-pc-dsh/sessions/2026/12/s2.raw.plain.jsonl#seq"), "raw 指针不对")

        from . import digest as digest_mod

        info = digest_mod.rebuild(repo)
        _check(info["sessions"] == 2, "digest 会话数不对：%s" % info)
        _check(info["shards"] == 1, "digest 分片数不对：%s" % info)
        merged = (repo / "data" / "digest" / "INDEX.md").read_text(encoding="utf-8")
        _check("代理证书排查" in merged and "raw 示例" in merged, "合并视图缺条目")
        hits = digest_mod.read_digest(repo, query="代理")
        _check(len(hits) == 1 and "代理证书排查" in hits[0], "digest 过滤不对：%s" % hits)

    return "MCP：search/recall/status + raw 时间线 + digest + 协议外壳 OK"


def _import_checks() -> str:
    """WorkBuddy 导出器：用合成事件验证映射。"""
    import tempfile

    from .importers import workbuddy as importer
    from .schema import validate_lines

    records = [
        {"type": "session-meta", "sessionId": "s1", "timestamp": 1766000000000},
        {"type": "ai-title", "aiTitle": "测试标题", "timestamp": 1766000001000},
        {"type": "message", "role": "user", "timestamp": 1766000002000,
         "content": [{"type": "input_text", "text": "你好"}]},
        {"type": "message", "role": "assistant", "timestamp": 1766000003000,
         "content": [{"type": "output_text", "text": "在"}]},
        {"type": "function_call", "callId": "c1", "name": "pwsh", "timestamp": 1766000004000,
         "arguments": "{\"command\":\"ls\"}"},
        {"type": "function_call_result", "callId": "c1", "name": "pwsh", "status": "success",
         "timestamp": 1766000005000, "output": {"type": "text", "text": "a.txt"}},
        {"type": "reasoning", "timestamp": 1766000006000},
    ]
    session = {"id": "s1", "title": "db 标题", "cwd": "C:/tmp",
               "created_at": 1766000000000, "updated_at": 1766000006000}
    header, payload, counts = importer.convert(session, records)
    _check(counts == {"turns": 1, "msgs": 2, "tools": 1}, "计数不对：%s" % counts)
    _check(header["title"] == "测试标题", "标题应取 ai-title：%s" % header["title"])
    _check([r["role"] for r in payload if r["type"] == "msg"] == ["user", "assistant"], "消息映射不对")
    tool = [r for r in payload if r["type"] == "tool"][0]
    _check(tool["result"] == "a.txt" and tool["ok"] is True, "工具结果没挂上：%s" % tool)

    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp)
        info = importer.to_staging(header, payload, staging)
        _check(info["path"].endswith(".jsonl.age"), "私密会话路径不对：%s" % info["path"])
        written = next(staging.rglob("*.jsonl"))
        errors = validate_lines(written.read_text(encoding="utf-8").split("\n"), "wb")
        _check(not errors, "WorkBuddy 产物未通过校验：%s" % errors[:2])
        _check(info["sha256"] == header["sha256"], "sidecar sha 不一致")

    return "import/workbuddy OK"


def main() -> int:
    rules = load_rules()

    raw = (FIXTURES / "secrets.txt").read_text(encoding="utf-8")
    cleaned, hits = redact_text(raw, rules)
    for leaked in (
        "S3cr3t",
        "ghp_0123456789",
        "fake-hunter2",
        "fakekeymaterial",
        "ZGVtbzpGYWtlUGFzcw",
        "eyJhbGciOiJIUzI1NiJ9",
        "AGE-SECRET-KEY-1FAKE",
    ):
        _check(leaked not in cleaned, "没有脱敏：%s" % leaked)
    _check("keep-me" in cleaned, "allow 标记行被误改")
    rule_ids = {hit.rule for hit in hits}
    _check(
        {
            "url_credentials",
            "github_token",
            "private_key_block",
            "jwt",
            "basic_auth_header",
            "age_secret_key",
        }.issubset(rule_ids),
        "命中的规则不全：%s" % sorted(rule_ids),
    )

    valid = (FIXTURES / "sample.jsonl").read_text(encoding="utf-8").split("\n")
    valid_errors = validate_lines(valid, "sample.jsonl")
    _check(not valid_errors, "合法样例校验失败：%s" % valid_errors)

    bad = (FIXTURES / "bad.jsonl").read_text(encoding="utf-8").split("\n")
    bad_errors = validate_lines(bad, "bad.jsonl")
    _check(len(bad_errors) >= 3, "非法样例应报多处错误，实际 %d 条" % len(bad_errors))

    plain = "普通文本：git、Docker、代理池，都不该被改动。"
    _check(redact_text(plain, rules)[0] == plain, "普通文本被误改")

    mcp_summary = _mcp_checks()
    import_summary = _import_checks()

    print(
        "selftest OK：%d 条规则；命中 %s；非法样例报错 %d 条；%s；%s"
        % (len(rules), sorted(rule_ids), len(bad_errors), mcp_summary, import_summary)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
