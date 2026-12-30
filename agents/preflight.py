"""Preflight: what an AI coding agent (or a person) should know *before* editing some files.

Reads the repository's history and the bug-risk forecast and answers four questions with evidence:
how fragile are these files, what usually has to change with them, who knows them, and how
careful should the change be.  It is deterministic: no model is involved, so an agent gets the
same answer every time and every claim can be checked against a commit.

Commit subjects and author names come from git, i.e. from anyone who ever pushed to the
repository.  They are shortened and stripped of control characters before they leave this module,
because an agent will read them as text.
"""
from __future__ import annotations

import re
import time
from collections.abc import Iterable

from ..history import HistoryStore
from ..risk_model import forecast

VERDICTS = ("proceed", "caution", "review_first")
_CTRL = re.compile(r"[\x00-\x1f\x7f`]")


def _clean(text: str, limit: int = 80) -> str:
    text = _CTRL.sub(" ", str(text)).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _days_ago(ts: int, now: int) -> int:
    return max(0, (now - ts) // 86400)


def _ago(days: int) -> str:
    return "in the most recent commits" if days <= 1 else f"{days} days ago"


def preflight(store: HistoryStore, paths: Iterable[str]) -> dict:
    wanted = [p.strip().lstrip("./") for p in dict.fromkeys(paths) if p and p.strip()][:25]
    fc = forecast(store)
    now = store.ref_ts or int(time.time())
    files: list[dict] = []
    also: dict[str, dict] = {}
    asks: dict[str, dict] = {}
    level = 0                      # index into VERDICTS
    reasons: list[tuple[int, str]] = []        # (how serious, sentence)
    dependents: dict[str, list[str]] = {}      # file -> files that import it and are not part of the change

    def raise_to(n: int, why: str) -> None:
        nonlocal level
        level = max(level, n)
        reasons.append((n, why))

    given = set(wanted)
    for path in wanted:
        fs = store._one("SELECT * FROM file_stats WHERE path=?", path)
        if fs is None or not fs["exist"]:
            files.append({"path": path, "known": False,
                          "note": "No history here: a new file, a path outside the mined commits, or one that no longer exists."})
            continue
        entry: dict = {"path": path, "known": True, "kind": fs["kind"], "risk": round(fs["score"]), "commits": fs["commits"],
                       "bus_factor": fs["bus_factor"], "last_changed_days_ago": _days_ago(fs["last_ts"], now),
                       "main_author": _clean(store._name(fs["top_author"]), 40), "main_author_share": round(fs["top_share"], 2)}
        fixes = store.recent_fixes(path, 3)
        entry["recent_fixes"] = [{"commit": f["hash"], "subject": _clean(f["subject"]), "days_ago": _days_ago(f["ts"], now)} for f in fixes]
        p = fc.files.get(path)
        rank = fc.rank(path)
        if p and fc.usable:
            entry["fix_probability_90d"] = round(p[0], 2)
            entry["riskier_than_pct_of_files"] = round(100 * (rank or 0))
            entry["why"] = [d for d, _ in p[1]]
        dep = store.dependencies(path, limit=3)
        if dep["read"] and dep["supported"]:
            entry["imported_by"] = dep["imported_by_total"]
            dependents[path] = [x for x in dep["imported_by"] if x not in given]
        files.append(entry)

        top5 = rank is not None and rank >= 0.95 and fc.usable
        recent_fix = bool(fixes) and _days_ago(fixes[0]["ts"], now) <= 60
        single = fs["bus_factor"] == 1 and fs["top_share"] >= 0.8 and fs["commits"] >= 5
        if fs["score"] >= 80 or (top5 and (single or recent_fix)):
            raise_to(2, f"`{path}` is among this repository's most fragile files")
        elif (rank is not None and rank >= 0.85 and fc.usable) or fs["score"] >= 50 or recent_fix:
            raise_to(1, f"`{path}` has needed bug fixes recently or is a hotspot")
        elif single:
            raise_to(1, f"only {entry['main_author']} knows `{path}`")

        for n in store.neighbours(path, min_shared=3, min_degree=0.3, limit=8):
            if n["path"] in given:
                continue
            other = store._one("SELECT kind, exist FROM file_stats WHERE path=?", n["path"])
            if not other or not other["exist"]:
                continue
            cur = also.get(n["path"])
            if not cur or n["of_file"] > cur["share_of_its_commits"]:
                also[n["path"]] = {"path": n["path"], "kind": other["kind"], "because_of": path, "commits_together": n["shared"],
                                   "share_of_its_commits": round(n["of_file"], 2), "of_your_file": round(n["shared"] / max(1, fs["commits"]), 2)}
        for o in store.ownership(path, limit=3):
            if o["email"]:
                a = asks.setdefault(o["email"], {"name": _clean(o["name"], 40), "files": [], "share": o["share"]})
                a["files"].append(path)

    companions = sorted(also.values(), key=lambda x: -x["share_of_its_commits"])[:6]
    strong = [c for c in companions if c["share_of_its_commits"] >= 0.6]
    if len(strong) >= 2:
        raise_to(2, f"{len(strong)} files that nearly always change with these are not part of this change")
    elif companions:
        raise_to(1, f"`{companions[0]['path']}` usually changes with `{companions[0]['because_of']}`")

    tests = [c["path"] for c in companions if c["kind"] == "test"][:3]
    reviewers = sorted(asks.values(), key=lambda a: -len(a["files"]) - a["share"])[:2]
    steps: list[str] = []
    for c in companions[:4]:
        steps.append(f"Also check `{c['path']}`: it changed in the same commit as `{c['because_of']}` {c['commits_together']} times, "
                     f"{round(100 * c['share_of_its_commits'])}% of its own commits.")
    for f in files:
        users = dependents.get(f["path"], [])
        if f.get("imported_by", 0) >= 3 and users:
            more = f["imported_by"] - len(users[:2])
            steps.append(f"`{f['path']}` is imported by {f['imported_by']} files, for example {', '.join('`' + u + '`' for u in users[:2])}"
                         f"{f' and {more} more' if more > 0 else ''}: check them if you change what it offers.")
            break
    fixed: dict[str, dict] = {}
    for f in files:
        if f.get("recent_fixes") and f["recent_fixes"][0]["days_ago"] <= 180:
            r = f["recent_fixes"][0]
            fixed.setdefault(r["commit"], {**r, "paths": []})["paths"].append(f["path"])
    for r in fixed.values():
        where = ", ".join(f"`{x}`" for x in r["paths"][:3])
        steps.append(f"Keep the change to {where} small and test it: a bug fix landed there {_ago(r['days_ago'])} ({r['commit']}: \"{r['subject']}\").")
    for a in reviewers:
        steps.append(f"Ask {a['name']} to review: {round(100 * a['share'])}% of the recent history on {', '.join('`' + x + '`' for x in a['files'][:2])}.")
    if tests:
        steps.append("Run or update: " + ", ".join(f"`{t}`" for t in tests) + ".")

    known = [f for f in files if f["known"]]
    verdict = VERDICTS[level]
    if not known:
        summary = "No history for these files. They look new, so there is nothing to warn about."
    elif level == 0:
        summary = "Nothing in the history argues for extra care."
    else:
        reasons.sort(key=lambda r: -r[0])          # the most serious reason leads; the sort is stable
        summary = reasons[0][1][0].upper() + reasons[0][1][1:] + "."
    model: dict = {"usable": fc.usable, "horizon_days": 90}
    if not fc.usable:
        model["note"] = "Too little bug-fix history here to forecast bugs reliably; the warnings use churn, coupling and ownership only."
    return {"verdict": verdict, "summary": summary, "reasons": [r for _, r in reasons[:5]], "files": files, "also_check": companions,
            "tests_to_run": tests, "ask": [{"name": a["name"], "files": a["files"][:3]} for a in reviewers],
            "next_steps": steps[:8], "model": model}


def _md(text: str) -> str:
    """Text from git inside a markdown comment: no links, mentions, code fences or HTML."""
    text = re.sub(r"[`\[\]()<>*_~|\\]", "", _clean(text, 100))
    return text.replace("@", "@\u200b")


def preflight_markdown(out: dict, heading: str = "### Before merging", brief: bool = False) -> str:
    """A compact markdown block for a pull-request comment or a terminal. ``brief`` leaves out what a review already lists."""
    label = {"proceed": "go ahead", "caution": "take care", "review_first": "get a review first"}[out["verdict"]]
    lines = [heading, "", f"**{label.capitalize()}.** {_md_sentence(out['summary'])}"]
    forecast = [f for f in out["files"] if f.get("fix_probability_90d", 0) >= 0.15]
    if forecast:
        lines += ["", "Likely to need a bug fix soon:"]
        for f in sorted(forecast, key=lambda x: -x["fix_probability_90d"])[:5]:
            why = f"; {f['why'][0]}" if f.get("why") else ""
            lines.append(f"- `{_path(f['path'])}`: {round(100 * f['fix_probability_90d'])}% chance in 90 days, riskier than {f['riskier_than_pct_of_files']}% of files{why}")
    if out["also_check"] and not brief:
        lines += ["", "Usually changes together, but not in this change:"]
        for c in out["also_check"][:4]:
            lines.append(f"- `{_path(c['path'])}` ({c['commits_together']} shared commits, {round(100 * c['share_of_its_commits'])}% of its own)")
    fixed = [f for f in out["files"] if f.get("recent_fixes") and f["recent_fixes"][0]["days_ago"] <= 180]
    if fixed:
        lines.append("")
    for f in fixed[:3]:
        r = f["recent_fixes"][0]
        lines.append(f"- `{_path(f['path'])}` had a bug fix {_ago(r['days_ago'])}: {_md(r['subject'])} ({r['commit']})")
    if out["ask"] and not brief:
        lines += ["", "Who knows this code: " + ", ".join(_md(a["name"]) for a in out["ask"]) + "."]
    return "\n".join(lines)


def _path(p: str) -> str:
    return p.replace("`", "")


def _md_sentence(text: str) -> str:
    return re.sub(r"`", "", text).replace("@", "@\u200b")


def agent_context(out: dict) -> str:
    """Plain factual sentences for an agent's context. Facts, not commands, so they read as project information."""
    parts = []
    for f in out["files"]:
        if not f["known"]:
            continue
        bits = [f"risk {f['risk']} of 100 in this repository"]
        if "fix_probability_90d" in f:
            bits.append(f"{round(100 * f['fix_probability_90d'])}% chance of a bug fix within 90 days, riskier than {f['riskier_than_pct_of_files']}% of files")
        if f["bus_factor"] == 1:
            bits.append(f"{f['main_author']} made {round(100 * f['main_author_share'])}% of its commits")
        if f.get("recent_fixes") and f["recent_fixes"][0]["days_ago"] <= 180:
            r = f["recent_fixes"][0]
            bits.append(f"bug fix {_ago(r['days_ago'])}: \"{r['subject']}\" ({r['commit']})")
        parts.append(f"RepoLens history for {f['path']}: " + "; ".join(bits) + ".")
    if out["also_check"]:
        parts.append("In past commits these usually changed together with it: " + ", ".join(
            f"{c['path']} ({round(100 * c['share_of_its_commits'])}% of its commits)" for c in out["also_check"][:4]) + ".")
    if out["tests_to_run"]:
        parts.append("Tests that usually change with it: " + ", ".join(out["tests_to_run"]) + ".")
    if out["ask"]:
        parts.append("People with the most recent history there: " + ", ".join(a["name"] for a in out["ask"]) + ".")
    return " ".join(parts)[:3000]
