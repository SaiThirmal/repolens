"""Issue triage agent: labels, priority, missing info, duplicates, likely files."""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

from ..history import HistoryStore
from ..index import CodeIndex, Hit, tokenize
from ..llm import LLM, OfflineLLM

LABEL_KEYWORDS: dict[str, tuple[str, ...]] = {
    "security": ("vulnerability", "cve", "xss", "csrf", "sql injection", "injection", "exploit", "data leak", "credential leak", "security", "privilege escalation", "rce"),
    "bug": ("bug", "incorrect", "wrong", "unexpected", "inaccurate", "error", "exception", "crash", "traceback", "fails", "failing", "broken", "regression", "doesn't work", "does not work", "not working", "500", "stack trace", "segfault", "hangs"),
    "documentation": ("typo", "documentation", "docs", "readme", "docstring", "unclear", "example is wrong"),
    "enhancement": ("feature request", "would be nice", "would be great", "support for", "please add", "proposal", "add support", "it would be", "enhancement"),
    "question": ("how do i", "how to", "how can i", "is it possible", "can i", "what is the best way", "help me"),
}
SEVERE_WORDS = ("crash", "data loss", "corrupt", "regression", "segfault", "deadlock", "cannot start", "outage")

SYSTEM = (
    "You are RepoLens, a friendly maintainer's assistant. Draft a short, welcoming reply (under 120 words) to the "
    "issue author. Thank them, mention duplicates and missing information if provided, and do not promise fixes "
    "or timelines. Use only the facts supplied."
)


@dataclass
class TriageResult:
    labels: list[str]
    priority: str
    missing_info: list[str] = field(default_factory=list)
    duplicates: list[tuple[int, str, float]] = field(default_factory=list)
    suggested_files: list[Hit] = field(default_factory=list)
    suggested_assignees: list[dict] = field(default_factory=list)
    reply: str = ""
    llm_used: bool = False

    def to_markdown(self, marker: str = "<!-- repolens -->") -> str:
        out = [marker, self.reply, "", "<details><summary>RepoLens triage</summary>", ""]
        out.append(f"- **Labels:** {', '.join(self.labels)}")
        out.append(f"- **Priority:** {self.priority}")
        if self.duplicates:
            dup = ", ".join(f"#{n} ({s:.0%})" for n, _, s in self.duplicates)
            out.append(f"- **Possible duplicates:** {dup}")
        if self.suggested_files:
            out.append("- **Likely relevant code:** " + ", ".join(f"`{h.chunk.ref}`" for h in self.suggested_files))
        if self.suggested_assignees:
            out.append("- **Who knows this code:** " + ", ".join(a["name"] for a in self.suggested_assignees))
        out += ["", "</details>"]
        return "\n".join(out)


def _classify(text: str) -> list[str]:
    lowered = text.lower()
    # Word-boundary match: a bare substring test lets "rce" fire inside "percent".
    scores = {
        label: sum(1 for kw in kws if re.search(rf"\b{re.escape(kw)}(?:s|es|ed)?\b", lowered))
        for label, kws in LABEL_KEYWORDS.items()
    }
    labels = [l for l, s in sorted(scores.items(), key=lambda kv: -kv[1]) if s > 0]
    if "?" in text and "question" not in labels and not labels:
        labels = ["question"]
    if "security" in labels:
        # A security issue is not also "just a bug" for routing purposes.
        labels = ["security"] + [l for l in labels if l not in ("security",)][:1]
    return labels[:2] or ["needs-triage"]


def _priority(labels: list[str], text: str) -> str:
    lowered = text.lower()
    if "security" in labels:
        return "P0"
    if "bug" in labels:
        return "P1" if any(w in lowered for w in SEVERE_WORDS) else "P2"
    return "P3"


def _missing_info(labels: list[str], text: str) -> list[str]:
    if "bug" not in labels:
        return []
    lowered = text.lower()
    missing = []
    if not re.search(r"steps? to reproduce|reproduc|^\s*1[.)]\s", lowered, re.M) and "```" not in text:
        missing.append("steps to reproduce (or a minimal code sample)")
    if not re.search(r"\bv?\d+\.\d+(\.\d+)?\b|version", lowered):
        missing.append("the version you are running")
    if not re.search(r"expected|actual|instead|should", lowered):
        missing.append("what you expected to happen versus what happened")
    if not re.search(r"traceback|stack ?trace|error:|exception|log", lowered) and "```" not in text:
        missing.append("the full error message or log output")
    return missing


def _cosine(a: Counter[str], b: Counter[str], idf: dict[str, float]) -> float:
    dot = sum(a[t] * b[t] * idf[t] ** 2 for t in a.keys() & b.keys())
    na = math.sqrt(sum((c * idf[t]) ** 2 for t, c in a.items()))
    nb = math.sqrt(sum((c * idf[t]) ** 2 for t, c in b.items()))
    return dot / (na * nb) if na and nb else 0.0


def find_duplicates(title: str, body: str, existing: list[dict], threshold: float = 0.35, k: int = 3) -> list[tuple[int, str, float]]:
    docs = [Counter(tokenize(f"{i['title']} {i['title']} {i.get('body') or ''}")) for i in existing]
    query = Counter(tokenize(f"{title} {title} {body}"))
    n = len(docs) + 1
    df: Counter[str] = Counter()
    for d in docs + [query]:
        df.update(d.keys())
    idf = {t: math.log(1 + n / c) for t, c in df.items()}
    scored = sorted(
        ((_cosine(query, d, idf), i) for d, i in zip(docs, existing, strict=False)),
        key=lambda x: -x[0],
    )
    return [(i["number"], i["title"], s) for s, i in scored[:k] if s >= threshold]


def triage_issue(
    title: str,
    body: str,
    existing_issues: list[dict] | None = None,
    index: CodeIndex | None = None,
    llm: LLM | None = None,
    self_number: int | None = None,
    history: HistoryStore | None = None,
) -> TriageResult:
    llm = llm or OfflineLLM()
    text = f"{title}\n{body or ''}"
    labels = _classify(text)
    result = TriageResult(labels=labels, priority=_priority(labels, text))
    result.missing_info = _missing_info(labels, text)

    others = [i for i in (existing_issues or []) if i.get("number") != self_number]
    result.duplicates = find_duplicates(title, body or "", others) if others else []
    if index is not None:
        result.suggested_files = index.search(text, k=3)
    if history and history.has_data() and result.suggested_files:
        result.suggested_assignees = history.likely_experts([h.chunk.path for h in result.suggested_files])

    # Offline reply, always built so we have a safe fallback.
    reply = ["Thanks for opening this issue!"]
    if result.duplicates:
        n, t, _ = result.duplicates[0]
        reply.append(f"It looks similar to #{n} (\"{t}\"), so it may be worth following that thread.")
    if result.missing_info:
        reply.append("To help us dig in, could you add: " + "; ".join(result.missing_info) + "?")
    elif "bug" in labels:
        reply.append("A maintainer will take a look soon.")
    result.reply = " ".join(reply)

    if llm.online:
        facts = (
            f"Title: {title}\nLabels: {', '.join(labels)}\n"
            f"Missing info: {'; '.join(result.missing_info) or 'none'}\n"
            f"Possible duplicate: {'#{} {}'.format(*result.duplicates[0][:2]) if result.duplicates else 'none'}"
        )
        text_out = llm.complete(SYSTEM, facts, max_tokens=300)
        if text_out:
            result.reply, result.llm_used = text_out, True
    return result
