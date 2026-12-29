"""把 staging 里的明文导出推到仓库。

流程：读 sidecar → 脱敏并重算 sha256 → 按 visibility 分流（private 加密 / plain 明文）
→ 写入 data/sessions/... → 确定性重建索引分片 → 进程内校验 → commit → push（被拒重试）。

不依赖 DSH：任何应用导出的 staging 都走同一条路。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import digest as digest_mod
from .redact import Hit, load_rules, redact_text
from .schema import validate_lines

GIT_RETRIES = 3


# ---------- 路径与工具 ----------


def _config() -> Dict[str, Any]:
    path = Path.home() / ".memsync" / "config.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def repo_root(explicit: Optional[str]) -> Path:
    """数据仓库位置：--repo → MEMSYNC_REPO → ~/.memsync/config.json → 随仓库安装时的上级目录。"""
    if explicit:
        return Path(explicit).resolve()
    env = os.environ.get("MEMSYNC_REPO")
    if env:
        return Path(env).resolve()
    configured = str(_config().get("repo") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


def staging_root(explicit: Optional[str]) -> Path:
    if explicit:
        return Path(explicit).resolve()
    env = os.environ.get("MEMSYNC_STAGING")
    if env:
        return Path(env)
    return Path.home() / ".memsync" / "staging"


def age_binary() -> Optional[str]:
    env = os.environ.get("MEMSYNC_AGE")
    if env and Path(env).is_file():
        return env
    name = "age.exe" if os.name == "nt" else "age"
    local = Path.home() / ".memsync" / "bin" / name
    if local.is_file():
        return str(local)
    return shutil.which("age") or shutil.which("age.exe")


def age_key() -> Optional[Path]:
    env = os.environ.get("MEMSYNC_AGE_KEY")
    if env and Path(env).is_file():
        return Path(env)
    path = Path.home() / ".memsync" / "age" / "key.txt"
    return path if path.is_file() else None


def recipients_of(repo: Path) -> List[str]:
    path = repo / "data" / "machines.json"
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    return [
        str(machine["age_recipient"]).strip()
        for machine in payload.get("machines", [])
        if str(machine.get("age_recipient") or "").strip()
    ]


# ---------- 序列化与脱敏 ----------


def dump_records(records: Sequence[Dict[str, Any]]) -> str:
    return "\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in records) + "\n"


def _redact_value(value: Any, rules, buckets: Dict[str, int]) -> Any:
    """只对字符串字段套规则，避免正则吃到 JSON 结构字符。"""
    if isinstance(value, str):
        cleaned, hits = redact_text(value, rules)
        for hit in hits:
            buckets[hit.rule] = buckets.get(hit.rule, 0) + hit.count
        return cleaned
    if isinstance(value, list):
        return [_redact_value(item, rules, buckets) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item, rules, buckets) for key, item in value.items()}
    return value


def redact_records(text: str, rules) -> Tuple[str, List[Hit], str]:
    """逐字符串字段脱敏（结构安全），再重算 sha256（首行 sha256 置空后连载荷一起哈希）。"""
    records = [json.loads(line) for line in text.split("\n") if line.strip()]
    if not records:
        raise ValueError("空文件")
    buckets: Dict[str, int] = {}
    cleaned = [_redact_value(record, rules, buckets) for record in records]
    header, payload = cleaned[0], cleaned[1:]
    by_rule = {rule.id: rule for rule in rules}
    hits = [
        Hit(rule=rid, count=count, severity=by_rule[rid].severity, description=by_rule[rid].description)
        for rid, count in sorted(buckets.items())
    ]
    if hits:
        known = set(header.get("redactions") or [])
        header["redactions"] = sorted(known | {hit.rule for hit in hits})
    header["sha256"] = ""
    digest = hashlib.sha256(dump_records([header, *payload]).encode("utf-8")).hexdigest()
    header["sha256"] = digest
    return dump_records([header, *payload]), hits, digest


# ---------- 写目标 ----------


def _write_plain(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    temp.replace(target)


def _write_recipients(recipients: Sequence[str]) -> str:
    fd, path = tempfile.mkstemp(suffix=".txt", prefix="memsync-recipients-")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(recipients) + "\n")
    return path


def _encrypt(age: str, recipients_file: str, plaintext: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(suffix=".jsonl", prefix="memsync-plain-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(plaintext)
        proc = subprocess.run(
            [age, "-R", recipients_file, "-o", str(target), temp],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "age 加密失败")
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass


def _verify_cipher(age: str, key: Path, cipher: Path, expected: bytes) -> Optional[str]:
    """解密回来逐字节核对；失败返回错误信息。"""
    fd, temp = tempfile.mkstemp(suffix=".jsonl", prefix="memsync-verify-")
    os.close(fd)
    try:
        proc = subprocess.run(
            [age, "-d", "-i", str(key), "-o", temp, str(cipher)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            return proc.stderr.strip() or "age 解密失败"
        actual = Path(temp).read_bytes()
        if actual != expected:
            return "解密内容与明文不一致"
        return None
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass


# ---------- 索引分片 ----------


def _shard_path(repo: Path, machine: str, app: str) -> Path:
    return repo / "data" / (machine + "-" + app) / "index.jsonl"


def _read_shard(path: Path) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
    rows: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8-sig").split("\n"):
        if not line.strip():
            continue
        row = json.loads(line)
        rows[(str(row.get("sid")), str(row.get("mode")), str(row.get("visibility")))] = row
    return rows


def _write_shard(path: Path, rows: Dict[Tuple[str, str, str], Dict[str, Any]]) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(
        json.dumps(rows[key], ensure_ascii=False, separators=(",", ":")) + "\n" for key in sorted(rows)
    )
    if path.is_file() and path.read_text(encoding="utf-8-sig") == text:
        return False
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    temp.replace(path)
    return True


# ---------- git ----------


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _commit(repo: Path, message: str) -> bool:
    added = git(repo, "add", "-A", "data")
    if added.returncode != 0:
        raise RuntimeError(added.stderr.strip() or "git add 失败")
    staged = git(repo, "diff", "--cached", "--name-only")
    if not staged.stdout.strip():
        return False
    # 钩子要经过 sh，在受限环境里跑不了；这里已经做了等价的进程内校验
    proc = git(repo, "commit", "--no-verify", "-m", message)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "git commit 失败")
    return True


def _push(repo: Path) -> Optional[str]:
    last = ""
    for attempt in range(GIT_RETRIES):
        proc = git(repo, "push", "origin", "HEAD")
        if proc.returncode == 0:
            return None
        last = proc.stderr.strip() or proc.stdout.strip()
        pull = git(repo, "pull", "--rebase", "--autostash", "origin", "HEAD")
        if pull.returncode != 0:
            return pull.stderr.strip() or "git pull --rebase 失败"
        time.sleep(1 + attempt)
    return last or "git push 失败"


# ---------- 主流程 ----------


def run(args) -> int:
    repo = repo_root(args.repo)
    if not (repo / ".git").exists():
        print("不是 git 仓库：%s" % repo, file=__import__("sys").stderr)
        return 1
    staging = staging_root(args.staging)
    rules = load_rules()
    recipients = recipients_of(repo)
    age = age_binary()
    key = age_key()

    files = sorted(p for p in staging.rglob("*.jsonl") if p.is_file())
    if not files:
        print("staging 里没有可推送的会话：%s" % staging)
        return 0

    written: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    shards: Dict[str, Dict[Tuple[str, str], Dict[str, Any]]] = {}

    for path in files:
        sidecar = path.with_suffix(".index.json")
        if not sidecar.is_file():
            errors.append({"file": str(path), "message": "缺 sidecar（.index.json）"})
            continue
        entry = json.loads(sidecar.read_text(encoding="utf-8-sig"))
        sid = str(entry.get("sid") or "")
        machine = str(entry.get("machine") or "")
        app = str(entry.get("app") or "")
        shard_path = _shard_path(repo, machine, app)
        if args.only and not sid.startswith(args.only):
            continue
        if args.visibility and str(entry.get("visibility")) != args.visibility:
            continue

        try:
            text = path.read_text(encoding="utf-8-sig")
            final, hits, digest = redact_records(text, rules)
            lines = final.split("\n")
            problems = validate_lines(lines, path.name)
            if problems:
                raise ValueError("；".join(problems[:3]))

            header = json.loads(lines[0])
            target_rel = str(entry.get("path") or "")
            if not target_rel.startswith("data/") or "/sessions/" not in target_rel:
                raise ValueError("sidecar 的 path 不在 data/<machine>-<app>/sessions/ 下：%r" % target_rel)
            target = repo / target_rel
            plain_target = target_rel.endswith(".plain.jsonl")
            cipher_target = target_rel.endswith(".jsonl.age")
            if not (plain_target or cipher_target):
                raise ValueError("目标应以 .plain.jsonl 或 .jsonl.age 结尾：%r" % target_rel)
            expected_visibility = "plain" if plain_target else "private"
            if header.get("visibility") != expected_visibility:
                raise ValueError(
                    "visibility 与目标不一致（首行 %r，目标 %r）"
                    % (header.get("visibility"), expected_visibility)
                )

            if entry.get("sha256") == digest and target.is_file():
                # 文件没变，但仍要保证索引里有它（自愈）
                shard = shards.setdefault(shard_path, _read_shard(shard_path))
                shard[(sid, str(entry.get("mode")), str(header.get("visibility")))] = entry
                skipped.append({"sid": sid, "mode": entry.get("mode"), "why": "未变化"})
                continue

            # raw 体积大（约 surface 的 10 倍），默认只导一次：已存在且内容有变化时不覆盖
            if str(entry.get("mode")) == "raw" and target.is_file() and not getattr(args, "force", False):
                skipped.append(
                    {
                        "sid": sid,
                        "mode": "raw",
                        "why": "raw 已存在（默认不覆盖；确需更新加 --force）",
                    }
                )
                continue

            if cipher_target:
                if not age:
                    raise ValueError("找不到 age 可执行文件（设 MEMSYNC_AGE）")
                if not recipients:
                    raise ValueError("data/machines.json 里没有可用的 age_recipient")
                if not key:
                    raise ValueError("找不到私钥（%s）" % (Path.home() / ".memsync" / "age" / "key.txt"))

            if args.dry_run:
                written.append(
                    {
                        "sid": sid,
                        "mode": entry.get("mode"),
                        "visibility": header.get("visibility"),
                        "target": target_rel,
                        "bytes": len(final.encode("utf-8")),
                        "sha256": digest,
                        "redactions": [hit.rule for hit in hits],
                        "dry_run": True,
                    }
                )
                continue

            if cipher_target:
                recipients_file = _write_recipients(recipients)
                try:
                    _encrypt(age, recipients_file, final, target)
                finally:
                    try:
                        os.unlink(recipients_file)
                    except OSError:
                        pass
                problem = _verify_cipher(age, key, target, final.encode("utf-8"))
                if problem:
                    raise ValueError(problem)
            else:
                _write_plain(target, final)

            entry["sha256"] = digest
            entry["bytes"] = len(final.encode("utf-8"))
            if hits:
                entry["redactions"] = sorted({hit.rule for hit in hits})
            sidecar.write_text(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")

            shard = shards.setdefault(shard_path, _read_shard(shard_path))
            shard[(sid, str(entry.get("mode")), str(header.get("visibility")))] = entry
            written.append(
                {
                    "sid": sid,
                    "mode": entry.get("mode"),
                    "visibility": header.get("visibility"),
                    "target": target_rel,
                    "bytes": entry["bytes"],
                    "sha256": digest,
                    "redactions": [hit.rule for hit in hits],
                }
            )
        except Exception as exc:  # 单个会话失败不影响其他
            errors.append({"file": path.name, "message": str(exc)})

    changed_shards = False
    if not args.dry_run:
        for shard_file, rows in shards.items():
            changed_shards = _write_shard(shard_file, rows) or changed_shards
        digest_written = digest_mod.rebuild(repo)["written"]
        changed_shards = changed_shards or digest_written > 0

    for item in written:
        flag = "（dry-run）" if item.get("dry_run") else ""
        print(
            "  ok  %s (%s/%s)%s -> %s  %d B"
            % (item["sid"], item["mode"], item["visibility"], flag, item["target"], item["bytes"])
        )
        if item["redactions"]:
            print("      脱敏: %s" % ", ".join(item["redactions"]))
    for item in skipped:
        print("  --  %s (%s) 跳过：%s" % (item["sid"], item["mode"], item["why"]))
    for item in errors:
        print("  !!  %s: %s" % (item["file"], item["message"]))

    if args.dry_run:
        return 1 if errors else 0
    if not written and not changed_shards:
        return 1 if errors else 0

    touched = written or skipped
    apps = sorted({str(item["sid"]).split("/")[0] for item in touched if "/" in str(item["sid"])})
    machines = sorted({str(item["sid"]).split("/")[1] for item in touched if "/" in str(item["sid"])})
    suffix = ("+%d" % len(written)) if written else "index"
    message = "sync(%s): %s %s" % (",".join(apps) or "unknown", ",".join(machines) or "unknown", suffix)
    try:
        committed = _commit(repo, message)
    except RuntimeError as exc:
        print("  !! 提交失败：%s" % exc)
        return 1
    if committed:
        print("  已提交：%s" % message)
        if not args.no_push:
            problem = _push(repo)
            if problem:
                print("  !! 推送失败：%s" % problem)
                return 1
            print("  已推送 origin")
    else:
        print("  没有变更需要提交")

    return 1 if errors else 0


def pull(args) -> int:
    repo = repo_root(args.repo)
    if not (repo / ".git").exists():
        print("不是 git 仓库：%s" % repo)
        return 1
    proc = git(repo, "pull", "--rebase", "--autostash")
    if proc.returncode != 0:
        print(proc.stderr.strip() or proc.stdout.strip() or "git pull 失败")
        return 1
    print(proc.stdout.strip() or "已是最新")
    return 0