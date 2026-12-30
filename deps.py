"""Who imports whom, read from import statements.

Co-change coupling says what *tends to* change together; this says what is *declared* to depend on what, so the
two can be read side by side. Python, JavaScript and TypeScript are read. An import is linked only when it
resolves to exactly one file in the repository; third-party and standard-library imports never match, and
anything ambiguous is left out rather than guessed.
"""
from __future__ import annotations

import ast
import posixpath
import re

PY_EXT = (".py",)
JS_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
SUPPORTED = PY_EXT + JS_EXT
LANGUAGES = "Python, JavaScript and TypeScript"

_JS_SPEC = [
    re.compile(r"""(?:import|export)\s+(?:[^'";]*?\s+from\s+)?["']([^"']+)["']"""),
    re.compile(r"""require\(\s*["']([^"']+)["']\s*\)"""),
    re.compile(r"""import\(\s*["']([^"']+)["']\s*\)"""),
]
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_LINE_COMMENT = re.compile(r"(?:^|(?<=\s))//.*$", re.M)


def is_supported(path: str) -> bool:
    return path.endswith(SUPPORTED)


def python_roots(files: set[str]) -> set[str]:
    """Folders absolute imports start from: the repository root, and the parent of every top-level package."""
    roots = {""}
    packages = {posixpath.dirname(p) for p in files if p.endswith("/__init__.py") or p == "__init__.py"}
    for pkg in packages:
        top = pkg
        while posixpath.dirname(top) in packages:
            top = posixpath.dirname(top)
        roots.add(posixpath.dirname(top))
    return roots


def _module_file(base: str, parts: list[str], files: set[str]) -> str | None:
    stem = posixpath.join(base, *parts) if parts else base
    for cand in (stem + ".py", posixpath.join(stem, "__init__.py")):
        if cand in files:
            return cand
    return None


def python_imports(path: str, text: str, files: set[str], roots: set[str]) -> set[str]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return set()
    here = posixpath.dirname(path)
    # A script or test outside any package can import its neighbours by name; a module inside a package cannot.
    bases = sorted(roots | ({here} if posixpath.join(here, "__init__.py") not in files else set()))
    found: set[str] = set()

    def absolute(parts: list[str]) -> str | None:
        hits = {m for b in bases if (m := _module_file(b, parts, files))}
        return hits.pop() if len(hits) == 1 else None      # more than one candidate: ambiguous, so none

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if hit := absolute(alias.name.split(".")):
                    found.add(hit)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module.split(".") if node.module else []
            base = here
            for _ in range(max(node.level - 1, 0)):
                base = posixpath.dirname(base)

            def resolve(parts: list[str], level: int = node.level, base: str = base) -> str | None:
                return _module_file(base, parts, files) if level else absolute(parts)

            if mod and (hit := resolve(mod)) or not mod and node.level and (hit := _module_file(base, [], files)):
                found.add(hit)
            for alias in node.names:                                              # "from pkg import module"
                if alias.name != "*" and (hit := resolve([*mod, alias.name])):
                    found.add(hit)
    found.discard(path)
    return found


def javascript_imports(path: str, text: str, files: set[str]) -> set[str]:
    text = _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", text))
    here = posixpath.dirname(path)
    found: set[str] = set()
    for pattern in _JS_SPEC:
        for spec in pattern.findall(text):
            if not spec.startswith("."):
                continue                                                           # a package, not a file in this repository
            base = posixpath.normpath(posixpath.join(here, spec))
            options = [base, *(base + e for e in JS_EXT), *(posixpath.join(base, "index" + e) for e in JS_EXT)]
            stem, ext = posixpath.splitext(base)
            if ext in (".js", ".jsx", ".mjs", ".cjs"):                              # TypeScript writes the compiled name
                options += [stem + e for e in (".ts", ".tsx")]
            for cand in options:
                if cand in files and cand != path:
                    found.add(cand)
                    break
    return found


def build_graph(sources: dict[str, str], files: set[str]) -> set[tuple[str, str]]:
    """Edges ``(importer, imported)`` between files that exist."""
    roots = python_roots(files)
    edges: set[tuple[str, str]] = set()
    for path, text in sources.items():
        if path.endswith(PY_EXT):
            targets = python_imports(path, text, files, roots)
        elif path.endswith(JS_EXT):
            targets = javascript_imports(path, text, files)
        else:
            continue
        edges.update((path, t) for t in targets)
    return edges
