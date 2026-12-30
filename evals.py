"""Evaluation harness.

Every agent has labelled cases under ``evals/``. ``repolens eval`` scores them and
exits non-zero below ``--min-score``, so a regression in rules, triage or
retrieval fails CI the same way a failing unit test would.

  review.json  {"diff", "expect_rules", "forbid_rules"}  -> precision / recall on rule ids
  triage.json  {"title", "body", "expect_label", "expect_priority", "expect_duplicate"?}
  ask.json     {"question", "expect_file"}                -> hit@3 over the fixture repo
"""
from __future__ import annotations

import json
from pathlib import Path

from .agents import review_diff, triage_issue
from .index import CodeIndex


def _load(directory: Path, name: str) -> list[dict]:
    p = directory / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def eval_review(cases: list[dict]) -> tuple[float, list[str]]:
    tp = fp = fn = 0
    notes: list[str] = []
    for c in cases:
        got = {f.rule for f in review_diff(c["diff"]).findings}
        want, forbid = set(c.get("expect_rules", [])), set(c.get("forbid_rules", []))
        tp += len(want & got)
        fn += len(want - got)
        fp += len(got & forbid) + len(got - want - forbid)
        if want - got or got - want:
            notes.append(f"review[{c['name']}]: missing={sorted(want - got)} unexpected={sorted(got - want)}")
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return f1, notes


def eval_triage(cases: list[dict], existing: list[dict]) -> tuple[float, list[str]]:
    ok = total = 0
    notes: list[str] = []
    for c in cases:
        r = triage_issue(c["title"], c["body"], existing)
        checks = [(c["expect_label"] in r.labels, "label"), (r.priority == c["expect_priority"], "priority")]
        if "expect_duplicate" in c:
            checks.append((bool(r.duplicates) and r.duplicates[0][0] == c["expect_duplicate"], "duplicate"))
        for passed, what in checks:
            total += 1
            ok += passed
            if not passed:
                notes.append(f"triage[{c['name']}]: {what} wrong (labels={r.labels} prio={r.priority} dup={r.duplicates[:1]})")
    return (ok / total if total else 1.0), notes


def eval_ask(cases: list[dict], repo: Path) -> tuple[float, list[str]]:
    index = CodeIndex.from_directory(repo)
    hits = 0
    notes: list[str] = []
    for c in cases:
        top = [h.chunk.path for h in index.search(c["question"], k=3)]
        if c["expect_file"] in top:
            hits += 1
        else:
            notes.append(f"ask[{c['name']}]: expected {c['expect_file']} in top3, got {top}")
    return (hits / len(cases) if cases else 1.0), notes


def run_all(directory: str, min_score: float) -> int:
    d = Path(directory)
    sections = {
        "review (F1)": eval_review(_load(d, "review.json")),
        "triage (accuracy)": eval_triage(_load(d, "triage.json"), _load(d, "existing_issues.json")),
        "ask (hit@3)": eval_ask(_load(d, "ask.json"), d / "fixture_repo"),
    }
    failed = False
    for name, (score, notes) in sections.items():
        status = "PASS" if score >= min_score else "FAIL"
        failed |= score < min_score
        print(f"{status}  {name:<20} {score:.2%}")
        for n in notes:
            print(f"      - {n}")
    return 1 if failed else 0
