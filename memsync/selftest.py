"""M0 自检。用法：`cd skill && python -m memsync.selftest`"""

from __future__ import annotations

from pathlib import Path

from .redact import load_rules, redact_text
from .schema import validate_lines

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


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

    print(
        "selftest OK：%d 条规则；命中 %s；非法样例报错 %d 条"
        % (len(rules), sorted(rule_ids), len(bad_errors))
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
