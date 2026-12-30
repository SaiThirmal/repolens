"""Plain-language explanations of what the history graph says.

Facts always come from ``HistoryStore``; the LLM (when configured) only rephrases
them, so an explanation can never contain a number the analytics did not produce.
"""
from __future__ import annotations

from ..history import HistoryStore
from ..llm import LLM, OfflineLLM
from ..text import plural

SYSTEM = (
    "You are a staff engineer explaining codebase risk to a teammate. Use ONLY the facts provided. "
    "Write 3-4 plain sentences: why this is risky, what usually breaks with it, and one concrete next step. "
    "Never invent numbers, names or files."
)


def explain_file(store: HistoryStore, path: str, llm: LLM | None = None) -> dict | None:
    d = store.file_detail(path)
    if not d:
        return None
    facts = {
        "path": d["path"], "risk_percentile": d["percentile"], "commits": d["commits"], "authors": d["authors"],
        "bus_factor": d["bus_factor"], "owner": d["top_author_name"], "owner_share": d["top_share"],
        "last_changed": d["last"], "coupled_with": [c["path"] for c in d["coupled"][:4]],
    }
    people = "person" if d["authors"] == 1 else "people"
    parts = [f"`{path}` has a higher risk score than {d['percentile']:.0f}% of code files: {plural(d['commits'], 'commit')} by {d['authors']} {people}, "
             f"last changed {d['last']}."]
    if d["coupled"]:
        top = d["coupled"][0]
        others = [c["path"] for c in d["coupled"][1:3]]
        line = f"`{top['path']}` also changed in {top['of_file']:.0%} of this file's commits ({top['shared']} of {d['commits']})"
        if others:
            line += f", and {' and '.join('`' + o + '`' for o in others)} often change with it too"
        parts.append(line + ". Check them when you change this file.")
    if d["bus_factor"] == 1:
        parts.append(f"{d['top_author_name']} made {d['top_share']:.0%} of its commits, so what is known about it sits with one person.")
    else:
        parts.append(f"{d['bus_factor']} people account for half of its commits; {d['top_author_name']} made the most ({d['top_share']:.0%}).")
    if d["coupled"]:
        parts.append(f"Next step: when you change it, look at {d['coupled'][0]['path']} too, and consider a test that exercises both.")
    else:
        parts.append("Next step: add tests before refactoring.")
    text, used = " ".join(parts), False
    llm = llm or OfflineLLM()
    if llm.online:
        out = llm.complete(SYSTEM, "Facts:\n" + "\n".join(f"- {k}: {v}" for k, v in facts.items()), max_tokens=300)
        if out:
            text, used = out, True
    return {"path": path, "explanation": text, "facts": facts, "llm_used": used}


def repo_brief(store: HistoryStore) -> dict:
    """A deterministic health summary: the three things most worth a maintainer's attention."""
    st = store.stats()
    hot = store.hotspots(3)
    risky = store.succession_risk(3)
    tf = store.truck_factor()
    findings = []
    if hot:
        findings.append(f"Riskiest file: `{hot[0]['path']}` ({hot[0]['commits']} commits, coupled with {hot[0]['fanout']} other file{'s' if hot[0]['fanout'] != 1 else ''}).")
    orphaned = [r for r in risky if r["orphaned"]]
    if orphaned:
        findings.append(f"`{orphaned[0]['path']}` is owned by {orphaned[0]['top_author_name']}, who has not committed since "
                        f"{orphaned[0]['owner_last_active']}.")
    if tf["truck_factor"]:
        names = [a["name"] for a in tf["critical_authors"][: tf["truck_factor"]]]
        who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        findings.append(f"Truck factor is {tf['truck_factor']}: if {who} left, most files would have no one who made a large share of their commits.")
    return {"stats": st, "findings": findings}
