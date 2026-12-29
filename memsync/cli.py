"""memsync 命令行：M0 只做脱敏检查、格式校验、提交闸门。

M1 起再加 push / pull / rebuild / search。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Sequence

from . import __version__
from . import push as push_mod
from .redact import changed_lines, has_blocking, load_rules, redact_file, redact_text
from .schema import validate_file

MAX_TEXT_BYTES = 8 * 1024 * 1024
MAX_CIPHER_BYTES = 40 * 1024 * 1024


def _cmd_version(_args: argparse.Namespace) -> int:
    print(__version__)
    return 0


def _cmd_redact(args: argparse.Namespace) -> int:
    rules = load_rules()
    exit_code = 0
    reports = []
    for raw in args.files:
        path = Path(raw)
        if not path.is_file():
            print("跳过（不存在）：%s" % path, file=sys.stderr)
            continue
        original, redacted, hits = redact_file(path, rules)
        blocking = has_blocking(hits)
        reports.append({"file": str(path), "hits": [hit.as_dict() for hit in hits], "blocking": blocking})
        if blocking and args.check:
            exit_code = 1
        if args.json:
            continue
        print("%s%s" % (path, "  [BLOCK]" if blocking else ""))
        if not hits:
            print("  未命中任何规则")
            continue
        for hit in hits:
            print("  %-24s x%-3d %s" % (hit.rule, hit.count, hit.description))
        for lineno, snippet in changed_lines(original, redacted, limit=args.max_preview):
            print("    L%d: %s" % (lineno, snippet))
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    return exit_code


def _cmd_schema(args: argparse.Namespace) -> int:
    exit_code = 0
    for raw in args.files:
        path = Path(raw)
        if not path.is_file():
            print("跳过（不存在）：%s" % path, file=sys.stderr)
            exit_code = 1
            continue
        errors = validate_file(path)
        if errors:
            exit_code = 1
            print("%s  [FAIL]" % path)
            for error in errors[:20]:
                print("  - " + error)
            if len(errors) > 20:
                print("  ... 还有 %d 条" % (len(errors) - 20))
        else:
            print("%s  [OK]" % path)
    return exit_code


def _staged_files() -> List[str]:
    try:
        proc = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return []
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _cmd_hook(args: argparse.Namespace) -> int:
    files = list(args.files) if args.files else _staged_files()
    rules = load_rules()
    problems: List[str] = []
    warnings: List[str] = []

    for raw in files:
        path = Path(raw)
        if not path.is_file():
            continue
        posix = raw.replace("\\", "/")
        size = path.stat().st_size

        if posix.endswith(".age"):
            if size > MAX_CIPHER_BYTES:
                problems.append("%s: 密文 %d 字节，超过 %d 上限" % (raw, size, MAX_CIPHER_BYTES))
            continue

        if posix.startswith("data/") and posix.endswith(".jsonl"):
            name = posix.rsplit("/", 1)[-1]
            if name == "index.jsonl":
                pass  # 索引分片：明文元数据，不是会话正文
            elif posix.endswith(".plain.jsonl"):
                pass  # 会话正文：下面继续做内容检查
            else:
                problems.append(
                    "%s: data/ 下的明文只允许 index.jsonl 或 .plain.jsonl；正文应加密成 .jsonl.age" % raw
                )
                continue

        if size > args.max_bytes:
            problems.append("%s: %d 字节，超过 %d 上限" % (raw, size, args.max_bytes))
            continue

        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            continue

        if posix.endswith(".plain.jsonl"):
            try:
                head = json.loads(text.split("\n", 1)[0])
            except (ValueError, TypeError):
                head = {}
            if not isinstance(head, dict) or head.get("visibility") != "plain":
                problems.append("%s: 明文会话首行必须声明 visibility=plain" % raw)

        _, hits = redact_text(text, rules)
        # 文档里的规则示例与测试夹具允许出现假密钥：只提示，不拦截
        soft = posix.startswith("docs/") or posix.startswith("skill/tests/")
        for hit in hits:
            if hit.severity != "block":
                continue
            line = "%s: 命中 %s x%d（%s）" % (raw, hit.rule, hit.count, hit.description)
            if soft:
                warnings.append(line)
            else:
                problems.append(line)

        if posix.endswith(".plain.jsonl"):
            for error in validate_file(path):
                problems.append(error)

    if warnings:
        print("memsync: 提示（文档里出现疑似密钥，建议改成占位符）", file=sys.stderr)
        for item in warnings:
            print("  ! " + item, file=sys.stderr)

    if problems:
        print("memsync: 提交被拦截", file=sys.stderr)
        for item in problems:
            print("  - " + item, file=sys.stderr)
        print("", file=sys.stderr)
        print("确认是误报时：在该行加 memsync:allow-secrets，或 git commit --no-verify 临时绕过。", file=sys.stderr)
        return 1

    print("memsync: 提交检查通过（%d 个文件）" % len(files))
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    from .importers import workbuddy as importer
    from .push import staging_root

    root = Path(args.root).expanduser() if args.root else Path.home() / ".workbuddy"
    if not root.is_dir():
        print("找不到目录：%s" % root, file=sys.stderr)
        return 1
    sessions = importer.read_sessions(root)
    if not sessions:
        print("没有读到会话（workbuddy.db 为空或未安装）")
        return 0

    if args.list_sessions or (not args.all and not args.session):
        print("  %d 个会话：" % len(sessions))
        for item in sorted(sessions, key=lambda row: row["updated_at"], reverse=True)[:20]:
            print(
                "    %s  %s  %s"
                % (item["id"][:8], importer._ms_to_iso(item["updated_at"]), item["title"][:40])
            )
        return 0

    picked = sessions if args.all else [s for s in sessions if s["id"].startswith(args.session)]
    if not picked:
        print("没有匹配的会话：%s" % args.session, file=sys.stderr)
        return 1

    staging = staging_root(args.staging)
    ok = 0
    for session in picked:
        transcript = importer.find_transcript(root, session["id"])
        if transcript is None:
            print("  !! %s 没找到正文文件" % session["id"][:8], file=sys.stderr)
            continue
        records = importer.read_records(transcript)
        header, payload, counts = importer.convert(session, records, visibility=args.visibility)
        info = importer.to_staging(header, payload, staging)
        ok += 1
        print(
            "  ok  %s  %s  (%d 轮 / %d 消息 / %d 工具) -> %s"
            % (
                session["id"][:8],
                header["title"][:24],
                counts["turns"],
                counts["msgs"],
                counts["tools"],
                info["path"],
            )
        )
    return 0 if ok else 1


def _cmd_sync(args: argparse.Namespace) -> int:
    """一键：先把本机应用导到 staging，再 push。"""
    # 只在显式指定应用时才导入：每个应用上传自己的记录，不代传
    if args.app:
        import_args = argparse.Namespace(
            app=args.app,
            session=None,
            all=True,
            list_sessions=False,
            visibility=args.visibility,
            root=None,
            staging=args.staging,
        )
        code = _cmd_import(import_args)
        if code != 0:
            return code
    else:
        print("  只推送（未指定 --app，不导入任何应用）")
    push_args = argparse.Namespace(
        repo=args.repo,
        staging=args.staging,
        dry_run=args.dry_run,
        no_push=args.no_push,
        only=None,
        visibility=args.visibility,
        force=args.force,
    )
    return push_mod.run(push_args)


def _cmd_rebuild(args: argparse.Namespace) -> int:
    from . import digest as digest_mod
    from .push import _commit, _push, repo_root

    repo = repo_root(args.repo)
    if not (repo / '.git').exists():
        print('不是 git 仓库：%s' % repo, file=sys.stderr)
        return 1
    info = digest_mod.rebuild(repo)
    print(
        '  会话 %d · 分片 %d · 写入 %d · 清理 %d'
        % (info['sessions'], info['shards'], info['written'], info['removed'])
    )
    print('  合并视图：%s' % info['index'])
    if args.commit and info['written'] + info['removed'] > 0:
        import subprocess as _sp

        _sp.run(['git', '-C', str(repo), 'add', 'data/digest'], capture_output=True, text=True)
        if _commit(repo, 'digest: rebuild'):
            print('  已提交')
            if args.push:
                problem = _push(repo)
                if problem:
                    print('  推送失败：%s' % problem, file=sys.stderr)
                    return 1
                print('  已推送')
    return 0


def _cmd_mcp(_args: argparse.Namespace) -> int:
    from .mcp_server import main as mcp_main

    return mcp_main()


def _cmd_push(args: argparse.Namespace) -> int:
    return push_mod.run(args)


def _cmd_pull(args: argparse.Namespace) -> int:
    return push_mod.pull(args)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="memsync", description="跨应用会话记忆同步（M0）")
    parser.add_argument("--version", action="store_true", help="打印版本")
    sub = parser.add_subparsers(dest="command")

    p_redact = sub.add_parser("redact", help="扫描并脱敏")
    p_redact.add_argument("files", nargs="+")
    p_redact.add_argument("--dry-run", action="store_true", help="只显示结果（默认行为）")
    p_redact.add_argument("--check", action="store_true", help="有 block 级命中时返回 1")
    p_redact.add_argument("--json", action="store_true", help="输出 JSON")
    p_redact.add_argument("--max-preview", type=int, default=6, help="每个文件最多展示几个被改写的行")
    p_redact.set_defaults(func=_cmd_redact)

    p_schema = sub.add_parser("schema", help="记录格式校验")
    p_schema.add_argument("action", choices=["check"])
    p_schema.add_argument("files", nargs="+")
    p_schema.set_defaults(func=_cmd_schema)

    p_hook = sub.add_parser("hook", help="git 钩子入口")
    p_hook.add_argument("stage", choices=["pre-commit"])
    p_hook.add_argument("--files", nargs="*", default=None, help="手动指定文件（测试用）")
    p_hook.add_argument("--max-bytes", type=int, default=MAX_TEXT_BYTES)
    p_hook.set_defaults(func=_cmd_hook)

    p_push = sub.add_parser("push", help="把 staging 推到仓库")
    p_push.add_argument("--repo")
    p_push.add_argument("--staging")
    p_push.add_argument("--dry-run", action="store_true", help="只显示计划，不写文件")
    p_push.add_argument("--no-push", action="store_true", help="只提交，不推送")
    p_push.add_argument("--only", help="只处理 sid 以此前缀开头的会话")
    p_push.add_argument("--force", action="store_true", help="覆盖已存在的 raw（默认不覆盖）")
    p_push.add_argument("--visibility", choices=["private", "plain"], help="只处理指定可见性")
    p_push.set_defaults(func=_cmd_push)

    p_pull = sub.add_parser("pull", help="从远端拉取并变基")
    p_pull.add_argument("--repo")
    p_pull.set_defaults(func=_cmd_pull)

    p_import = sub.add_parser("import", help="从应用本地存储导出到 staging")
    p_import.add_argument("--app", required=True, choices=["workbuddy"])
    p_import.add_argument("--session", help="会话 id（前缀匹配）；与 --all 二选一")
    p_import.add_argument("--all", action="store_true", help="导出全部会话")
    p_import.add_argument("--list", dest="list_sessions", action="store_true", help="只列会话，不导出")
    p_import.add_argument("--visibility", choices=["private", "plain"], default="private")
    p_import.add_argument("--root", help="应用数据目录（默认 ~/.workbuddy）")
    p_import.add_argument("--staging")
    p_import.set_defaults(func=_cmd_import)

    p_sync = sub.add_parser("sync", help="一键：导出本机应用 + 推送")
    p_sync.add_argument("--app", choices=["workbuddy"], help="要导入的应用；不填则只推送")
    p_sync.add_argument("--repo")
    p_sync.add_argument("--staging")
    p_sync.add_argument("--visibility", choices=["private", "plain"], default="private")
    p_sync.add_argument("--dry-run", action="store_true")
    p_sync.add_argument("--no-push", action="store_true")
    p_sync.add_argument("--force", action="store_true", help="覆盖已存在的 raw")
    p_sync.set_defaults(func=_cmd_sync)

    p_rebuild = sub.add_parser("rebuild", help="重建摘要分片与合并视图")
    p_rebuild.add_argument('--repo')
    p_rebuild.add_argument('--commit', action='store_true', help='写完顺手提交')
    p_rebuild.add_argument('--push', action='store_true', help='提交后推送')
    p_rebuild.set_defaults(func=_cmd_rebuild)

    p_mcp = sub.add_parser("mcp", help="以 stdio 方式运行 MCP server（只读检索）")
    p_mcp.set_defaults(func=_cmd_mcp)

    p_version = sub.add_parser("version", help="打印版本")
    p_version.set_defaults(func=_cmd_version)

    args = parser.parse_args(argv)
    if getattr(args, "version", False):
        print(__version__)
        return 0
    handler = getattr(args, "func", None)
    if handler is None:
        parser.print_help()
        return 0
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
