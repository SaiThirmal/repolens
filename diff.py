"""Minimal unified-diff parser that tracks new-file line numbers."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)")
_SYMBOL_DEF = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:def|class|function|func|fn)\s+([A-Za-z_]\w{3,})"
    r"|^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_]\w{3,})\s*=\s*(?:async\s*)?(?:\(|function)"
)


def symbol_of(line: str) -> str | None:
    """Name of the function/class defined on this line, if any."""
    m = _SYMBOL_DEF.match(line)
    name = (m.group(1) or m.group(2)) if m else None
    return name if name and not name.startswith("__") else None


@dataclass
class AddedLine:
    number: int  # line number in the new version of the file
    text: str


@dataclass
class FileDiff:
    path: str
    old_path: str | None = None
    is_new: bool = False
    is_deleted: bool = False
    added: list[AddedLine] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    touched_symbols: list[str] = field(default_factory=list)  # enclosing defs of changed lines

    @property
    def additions(self) -> int:
        return len(self.added)

    @property
    def deletions(self) -> int:
        return len(self.removed)


def parse_diff(text: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    new_line = 0
    in_hunk = False
    old_left = new_left = 0
    scope: str | None = None

    def touch() -> None:
        if current is not None and scope and scope not in current.touched_symbols:
            current.touched_symbols.append(scope)

    for raw in text.split("\n"):
        raw = raw.rstrip("\r")
        if raw.startswith("diff --git "):
            parts = raw.split(" ")
            b_path = parts[-1][2:] if parts[-1].startswith("b/") else parts[-1]
            a_path = parts[-2][2:] if parts[-2].startswith("a/") else parts[-2]
            current = FileDiff(path=b_path, old_path=a_path)
            files.append(current)
            in_hunk = False
            continue
        if current is None:
            continue
        if not in_hunk:
            if raw.startswith("new file mode"):
                current.is_new = True
            elif raw.startswith("deleted file mode"):
                current.is_deleted = True
            elif raw.startswith("+++ "):
                target = raw[4:].strip()
                if target == "/dev/null":
                    current.is_deleted = True
                elif target.startswith("b/"):
                    current.path = target[2:]
            elif raw.startswith("--- ") and raw[4:].strip() == "/dev/null":
                current.is_new = True
        m = _HUNK.match(raw)
        if m:
            new_line = int(m.group(3))
            old_left = int(m.group(2)) if m.group(2) is not None else 1
            new_left = int(m.group(4)) if m.group(4) is not None else 1
            in_hunk = True
            scope = symbol_of(m.group(5))
            continue
        if not in_hunk:
            continue
        # "+++"/"---" are content (e.g. a removed "-- sql comment") while the hunk header's
        # line counts say more lines are still due.
        if raw.startswith("+") and (not raw.startswith("+++") or new_left > 0):
            scope = symbol_of(raw[1:]) or scope
            current.added.append(AddedLine(new_line, raw[1:]))
            touch()
            new_line += 1
            new_left -= 1
        elif raw.startswith("-") and (not raw.startswith("---") or old_left > 0):
            scope = symbol_of(raw[1:]) or scope
            current.removed.append(raw[1:])
            touch()
            old_left -= 1
        elif raw.startswith("\\"):
            continue
        else:
            scope = symbol_of(raw[1:]) or scope
            new_line += 1
            old_left -= 1
            new_left -= 1
    return files


def is_test_path(path: str) -> bool:
    p = path.lower()
    name = p.rsplit("/", 1)[-1]
    return (
        "/tests/" in f"/{p}"
        or "/test/" in f"/{p}"
        or name.startswith("test_")
        or "/__tests__/" in f"/{p}"
        or name.endswith(("_test.py", "_test.go", "_test.js", "_spec.rb", "test.java", "tests.java"))
        or any(f".{k}." in name for k in ("test", "spec")) and name.endswith((".js", ".jsx", ".ts", ".tsx"))
    )


CODE_EXTENSIONS = (
    ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".java", ".rb", ".rs", ".c", ".cc",
    ".cpp", ".h", ".hpp", ".cs", ".php", ".kt", ".swift", ".sh",
)


def is_code_path(path: str) -> bool:
    return path.lower().endswith(CODE_EXTENSIONS)
