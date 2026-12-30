"""PR review agent: rules + blast radius + test-gap detection + optional LLM summary."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..diff import FileDiff, is_code_path, is_test_path, parse_diff
from ..index import CodeIndex
from ..history import HistoryStore
from ..llm import LLM, OfflineLLM
from ..rules import SEVERITY_ORDER, Finding, scan_diff


def _safe(text: str) -> str:
    """Git-derived names go into bot comments: neutralise links, mentions and code fences."""
    text = re.sub(r"[`\[\]()<>*_~|]", "", str(text))
    return text.replace("@", "@\u200b")


SEVERITY_WEIGHT = {"critical": 40, "high": 15, "medium": 5, "low": 1}
SYSTEM = (
    "You are RepoLens, a senior engineer reviewing a pull request. Use ONLY the facts provided. "
    "Write 3-5 plain sentences: what the change does, the biggest risk, and what to check before merging. "
    "Do not invent files, functions or behaviour that are not listed."
)


def _fanout(n: int) -> str:
    return "no other file usually changes with it" if n == 0 else f"often changes with {n} other file{'' if n == 1 else 's'}"


@dataclass
class BlastRadius:
    symbol: str
    defined_in: str
    references: list[tuple[str, int, str]]


@dataclass
class ReviewResult:
    files: list[FileDiff]
    findings: list[Finding]
    blast_radius: list[BlastRadius] = field(default_factory=list)
    untested: list[str] = field(default_factory=list)
    risk_score: int = 0
    risk_level: str = "low"
    summary: str = ""
    llm_used: bool = False
    signals: dict | None = None  # history-derived facts (see HistoryStore.review_signals)
    preflight: dict | None = None  # verdict and forecast for the files this change touches

    @property
    def additions(self) -> int:
        return sum(f.additions for f in self.files)

    @property
    def deletions(self) -> int:
        return sum(f.deletions for f in self.files)

    def inline_comments(self, min_severity: str = "medium") -> list[dict]:
        floor = SEVERITY_ORDER[min_severity]
        return [
            {
                "path": f.path,
                "line": f.line,
                "side": "RIGHT",
                "body": f"**{f.severity.upper()} · `{f.rule}`**: {f.message}\n\n> {f.suggestion}",
            }
            for f in self.findings
            if SEVERITY_ORDER[f.severity] >= floor
        ]

    def to_markdown(self, marker: str = "<!-- repolens -->") -> str:
        badge = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🟢"}[self.risk_level]
        out = [
            marker,
            f"## RepoLens review {badge} risk: **{self.risk_level}** ({self.risk_score}/100)",
            "",
            self.summary,
            "",
            f"`{len(self.files)}` files · `+{self.additions}` / `-{self.deletions}`",
        ]
        if self.findings:
            out += ["", "### Findings", "", "| Severity | Where | Issue |", "|---|---|---|"]
            for f in self.findings[:15]:
                out.append(f"| {f.severity} | `{f.path.replace(chr(96), '')}:{f.line}` | {f.message} {f.suggestion} |")
            if len(self.findings) > 15:
                out.append(f"\n_…and {len(self.findings) - 15} more._")
        if self.blast_radius:
            out += ["", "### Blast radius", "", "Code outside this PR that references what you changed:"]
            for b in self.blast_radius:
                refs = ", ".join(f"`{p}:{n}`" for p, n, _ in b.references)
                out.append(f"- `{b.symbol}` (in `{b.defined_in}`) is used in {refs}")
        sig = self.signals or {}
        if sig.get("missing_cochange"):
            out += ["", "### Usually changes together, but not in this PR", ""]
            for m in sig["missing_cochange"]:
                out.append(f"- `{m['path'].replace(chr(96), '')}` changed in the same commit as `{m['because_of']}` {m['shared']} times, {m['of_file']:.0%} of that file's commits")
        if sig.get("hotspots_touched"):
            out += ["", "### Hotspots touched", ""]
            out += [f"- `{h['path']}` (risk {h['score']:.0f}, where 100 is this repository's riskiest file; {h['commits']} commits; {_fanout(h['fanout'])})"
                    for h in sig["hotspots_touched"]]
        if sig.get("suggested_reviewers"):
            out += ["", "### Suggested reviewers", ""]
            out += [f"- **{_safe(r['name'])}**: history on " + ", ".join(f"`{f}`" for f in r["files"]) for r in sig["suggested_reviewers"]]
        if sig.get("single_owner"):
            out += ["", "### Single-owner files", ""]
            out += [f"- `{o['path']}`: {_safe(o['owner'])} made {o['share']:.0%} of its commits" for o in sig["single_owner"]]
        if self.preflight and self.preflight["verdict"] != "proceed" or (self.preflight and any(f.get("fix_probability_90d", 0) >= 0.15 for f in self.preflight["files"])):
            from .preflight import preflight_markdown

            out += ["", preflight_markdown(self.preflight, brief=True)]
        if self.untested:
            out += ["", "### Test gap", "", "Source changed with no accompanying test changes:"]
            out += [f"- `{p}`" for p in self.untested]
        if not (self.findings or self.blast_radius or self.untested or any(sig.get(k) for k in ('missing_cochange', 'hotspots_touched'))):
            out += ["", "No issues found by the automated checks."]
        out += ["", "<sub>Automated review: verify before merging.</sub>"]
        return "\n".join(out)


def _risk(findings: list[Finding], files: list[FileDiff], untested: list[str], blast: list[BlastRadius],
          signals: dict | None = None) -> tuple[int, str]:
    score = sum(SEVERITY_WEIGHT[f.severity] for f in findings)
    churn = sum(f.additions + f.deletions for f in files)
    score += min(15, churn // 40)
    score += min(10, 5 * len(untested))
    score += min(10, 3 * len(blast))  # changed symbols that other code depends on
    sig = signals or {}
    score += min(12, 6 * len(sig.get("missing_cochange", [])))   # likely-forgotten files
    score += min(16, 8 * len(sig.get("hotspots_touched", [])))   # fragile code under change
    score += min(6, 3 * len(sig.get("single_owner", [])))
    score = min(100, score)
    if any(f.severity == "critical" for f in findings) or score >= 60:
        level = "critical"
    elif score >= 30 or any(f.severity == "high" for f in findings):
        level = "high"
    elif score >= 10:
        level = "medium"
    else:
        level = "low"
    return score, level


def _n(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _offline_summary(files: list[FileDiff], findings: list[Finding], untested: list[str], level: str,
                     signals: dict | None = None) -> str:
    code = [f.path for f in files if is_code_path(f.path) and not is_test_path(f.path)]
    parts = [f"This change touches {_n(len(files), 'file')}, {len(code)} of them source code."]
    if findings:
        worst = findings[0]
        parts.append(
            f"The most serious issue is a {worst.severity}-severity `{worst.rule}` finding at "
            f"`{worst.path}:{worst.line}`; {_n(len(findings), 'finding')} in total."
        )
    else:
        parts.append("The automated checks found no security or hygiene problems.")
    if untested:
        parts.append("No test files changed in this diff.")
    if signals and signals.get("missing_cochange"):
        m = signals["missing_cochange"][0]
        parts.append(f"History suggests `{m['path'].replace(chr(96), '')}` often changes with `{m['because_of']}`, but it is not part of this PR.")
    if signals and signals.get("hotspots_touched"):
        parts.append(f"It touches {_n(len(signals['hotspots_touched']), 'historical hotspot')}.")
    parts.append(f"Overall risk is {level}.")
    return " ".join(parts)


def review_diff(diff_text: str, index: CodeIndex | None = None, llm: LLM | None = None,
                history: HistoryStore | None = None, pr_author: str | None = None) -> ReviewResult:
    llm = llm or OfflineLLM()
    files = parse_diff(diff_text)
    findings = scan_diff(files)
    changed_paths = {f.path for f in files}

    blast: list[BlastRadius] = []
    if index is not None:
        budget = 20   # symbol lookups per review: each one scans the index
        for f in files:
            if budget <= 0:
                break
            if f.is_deleted or not is_code_path(f.path) or is_test_path(f.path):
                continue
            for symbol in f.touched_symbols[:4]:
                if budget <= 0:
                    break
                budget -= 1
                refs = index.find_symbol(symbol, exclude_paths=changed_paths, limit=4)
                if refs:
                    blast.append(BlastRadius(symbol, f.path, refs))

    source_changed = [f.path for f in files if is_code_path(f.path) and not is_test_path(f.path) and not f.is_deleted and f.additions]
    tests_changed = any(is_test_path(f.path) for f in files)
    untested = [] if tests_changed else source_changed

    signals = history.review_signals([f.path for f in files if not f.is_deleted], pr_author) if history and history.has_data() else None
    score, level = _risk(findings, files, untested, blast, signals)
    result = ReviewResult(files, findings, blast, untested, score, level, signals=signals)
    if history and history.has_data():
        from .preflight import preflight

        try:
            result.preflight = preflight(history, [f.path for f in files if not f.is_deleted])
        except Exception:     # the forecast is an extra; a failure in it must not lose the review
            result.preflight = None
    result.summary = _offline_summary(files, findings, untested, level, signals)

    if llm.online:
        facts = [
            f"Files: {', '.join(sorted(changed_paths)[:20])}",
            f"Additions/deletions: +{result.additions}/-{result.deletions}",
            f"Risk: {level} ({score}/100)",
            "Findings:\n" + "\n".join(f"- {x.severity} {x.rule} {x.path}:{x.line} {x.message}" for x in findings[:10]) if findings else "Findings: none",
            "Referenced elsewhere:\n" + "\n".join(f"- {b.symbol} used in {len(b.references)} other place(s)" for b in blast) if blast else "Referenced elsewhere: nothing found",
            f"Tests changed: {'yes' if tests_changed else 'no'}",
        ]
        if signals:
            facts.append("History: " + "; ".join(filter(None, [
                f"{len(signals['missing_cochange'])} file(s) usually changed together are missing" if signals["missing_cochange"] else "",
                f"{len(signals['hotspots_touched'])} historical hotspot(s) touched" if signals["hotspots_touched"] else "",
            ])) or "History: nothing notable")
        text = llm.complete(SYSTEM, "\n".join(facts), max_tokens=400)
        if text:
            result.summary, result.llm_used = text, True
    return result
