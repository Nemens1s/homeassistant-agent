"""Comment ratchet: the project bans `#` comments in app/ and tests/.

Tool pragmas (noqa, type: ignore, pragma: no cover, fmt:) are not comments.
Files that still carry comments are listed in .comment-baseline.json with
their count; a count may only go down.

    uv run python scripts/comments.py check            # what CI runs (via pytest)
    uv run python scripts/comments.py report           # per-file counts
    uv run python scripts/comments.py strip FILE...    # delete comments, keep pragmas
    uv run python scripts/comments.py baseline         # rewrite the baseline
"""

from __future__ import annotations

import ast
import io
import json
import re
import subprocess
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / ".comment-baseline.json"
SCOPES = ["app", "tests"]

PRAGMA = re.compile(
    r"(noqa(?::\s*[A-Z]+[0-9]+(?:\s*,\s*[A-Z]+[0-9]+)*)?"
    r"|type:\s*ignore(?:\[[^\]]*\])?"
    r"|pragma:\s*no\s*cover"
    r"|fmt:\s*(?:on|off|skip))"
)


def python_files() -> list[Path]:
    out = subprocess.check_output(["git", "ls-files", *SCOPES], cwd=ROOT, text=True)
    files = []
    for name in out.split():
        if name.endswith(".py"):
            files.append(ROOT / name)
    return files


def comment_tokens(source: str) -> list[tokenize.TokenInfo]:
    tokens = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            tokens.append(token)
    return tokens


def pragmas_in(text: str) -> list[str]:
    found = []
    for match in PRAGMA.finditer(text):
        found.append(match.group(0))
    return found


def is_pragma_only(text: str) -> bool:
    body = text.lstrip("#").strip()
    for pragma in pragmas_in(text):
        body = body.replace(pragma, "")
    return body.strip(" #,;") == ""


def count(path: Path) -> int:
    total = 0
    for token in comment_tokens(path.read_text()):
        if not is_pragma_only(token.string):
            total += 1
    return total


def counts() -> dict[str, int]:
    result = {}
    for path in python_files():
        n = count(path)
        if n:
            result[str(path.relative_to(ROOT))] = n
    return result


def load_baseline() -> dict[str, int]:
    if not BASELINE.exists():
        return {}
    return json.loads(BASELINE.read_text())


def violations() -> list[str]:
    baseline = load_baseline()
    current = counts()
    problems = []
    for name, n in sorted(current.items()):
        allowed = baseline.get(name, 0)
        if n > allowed:
            problems.append(f"{name}: {n} comments, baseline allows {allowed}")
    for name, allowed in sorted(baseline.items()):
        n = current.get(name, 0)
        if n < allowed:
            problems.append(
                f"{name}: down to {n} from {allowed}; run "
                "`uv run python scripts/comments.py baseline` to lock it in"
            )
    return problems


def strip(path: Path) -> int:
    source = path.read_text()
    lines = source.splitlines(keepends=True)
    removed = 0
    drop_lines = set()
    for token in reversed(comment_tokens(source)):
        row, col = token.start
        line = lines[row - 1]
        if is_pragma_only(token.string):
            continue
        kept = pragmas_in(token.string)
        before = line[:col]
        ending = "\n" if line.endswith("\n") else ""
        removed += 1
        if before.strip() == "" and not kept:
            drop_lines.add(row - 1)
        elif kept:
            lines[row - 1] = before.rstrip() + "  # " + kept[0] + ending
            if before.strip() == "":
                lines[row - 1] = before + "# " + kept[0] + ending
        else:
            lines[row - 1] = before.rstrip() + ending
    new_lines = []
    for index, line in enumerate(lines):
        if index not in drop_lines:
            new_lines.append(line)
    new_source = "".join(new_lines)
    ast.parse(new_source)
    path.write_text(new_source)
    return removed


def main(argv: list[str]) -> int:
    command = argv[0] if argv else "check"
    if command == "check":
        problems = violations()
        for problem in problems:
            print(problem)
        return 1 if problems else 0
    if command == "report":
        current = counts()
        for name, n in sorted(current.items(), key=lambda item: -item[1]):
            print(f"{n:5d}  {name}")
        print(f"{sum(current.values()):5d}  total")
        return 0
    if command == "baseline":
        BASELINE.write_text(json.dumps(counts(), indent=2, sort_keys=True) + "\n")
        return 0
    if command == "strip":
        for name in argv[1:]:
            print(f"{strip(Path(name).resolve()):4d}  {name}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
