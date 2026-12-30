"""The repository over time: how knowledge, bug fixes and activity have moved, and the story of a file.

Everything is recomputed from the history database at past dates, using only commits up to each date.
At the last date the truck factor equals the one on the People page, which the tests check.
"""
from __future__ import annotations

import bisect
import datetime as dt
from collections import Counter, defaultdict

from .history import ACTIVE_WINDOW_DAYS, HistoryStore, greedy_truck
from .risk_model import is_fix

DAY = 86400
QUARTER = 91 * DAY
MIN_FILES = 5


def _date(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


def timeline(store: HistoryStore) -> dict:
    """One point per quarter: commits and bug fixes in it, truck factor, people and ownerless files at its end,
    and the code files changed most in the 180 days before it."""
    key = (store.ref_ts, store._count("SELECT COUNT(*) FROM commits"))
    hit = getattr(store, "_timeline_cache", None)
    if hit and hit[0] == key:
        return hit[1]

    rows = store._all(
        "SELECT c.hash, c.ts, c.author, ch.path, f.kind FROM commits c JOIN changes ch ON ch.hash = c.hash "
        "JOIN file_stats f ON f.path = ch.path WHERE c.skipped = 0 AND f.exist = 1 ORDER BY c.ts, c.hash")
    commits = store._all("SELECT ts, subject, author FROM commits WHERE skipped IN (0, 1) ORDER BY ts")
    if not rows or not commits:
        result = {"points": [], "window_days": ACTIVE_WINDOW_DAYS}
        store._timeline_cache = (key, result)
        return result

    first, last = commits[0]["ts"], commits[-1]["ts"]
    cuts, t = [], first + QUARTER
    while t < last:
        cuts.append(t)
        t += QUARTER
    cuts.append(last)

    commit_ts = [c["ts"] for c in commits]
    fix_flags = [is_fix(c["subject"] or "") for c in commits]
    last_seen: dict[str, int] = {}            # author -> latest commit so far (mass commits count: they prove presence)
    ci = 0
    per_file: dict[str, Counter] = defaultdict(Counter)
    recent: list[tuple[int, str, str]] = []   # (ts, path, kind) of code changes, for the trailing window
    ri = 0
    out, prev = [], first
    for cut in cuts:
        while ci < len(commits) and commits[ci]["ts"] <= cut:
            last_seen[commits[ci]["author"]] = commits[ci]["ts"]
            ci += 1
        while ri < len(rows) and rows[ri]["ts"] <= cut:
            r = rows[ri]
            per_file[r["path"]][r["author"]] += 1
            if r["kind"] in ("source", "test"):
                recent.append((r["ts"], r["path"], r["kind"]))
            ri += 1
        if len(per_file) < MIN_FILES:
            prev = cut
            continue
        owners: dict[str, set[str]] = {}
        for path, by in per_file.items():
            total = sum(by.values())
            top = max(by.values())
            owners[path] = {a for a, n in by.items() if n / total >= 0.3 or n == top and a == min(x for x, m in by.items() if m == top)}
        active = {a for a, ts in last_seen.items() if cut - ts <= ACTIVE_WINDOW_DAYS * DAY}
        truck = greedy_truck(owners)
        ownerless = sum(1 for o in owners.values() if not (o & active))
        window = Counter(p for ts, p, _ in recent if cut - ts <= ACTIVE_WINDOW_DAYS * DAY)
        lo, hi = bisect.bisect_right(commit_ts, prev), bisect.bisect_right(commit_ts, cut)
        out.append({
            "date": _date(cut), "commits": hi - lo, "fixes": sum(fix_flags[lo:hi]), "files": len(owners),
            "truck_factor": len(truck), "active_people": len(active), "ownerless_share": round(ownerless / len(owners), 3),
            "top_files": [{"path": p, "commits": n} for p, n in window.most_common(10)],
        })
        prev = cut
    result = {"points": out, "window_days": ACTIVE_WINDOW_DAYS}
    store._timeline_cache = (key, result)
    return result


def file_story(store: HistoryStore, path: str) -> list[dict]:
    """A few moments that explain how a file got to where it is: where it began, the biggest changes,
    who looked after it, when bug fixes clustered and when it sat untouched."""
    rows = store._all(
        "SELECT c.hash, c.ts, c.subject, c.author, ch.add_ a, ch.del_ d FROM commits c JOIN changes ch ON ch.hash = c.hash "
        "WHERE ch.path = ? AND c.skipped = 0 ORDER BY c.ts", path)
    if not rows:
        return []
    name = store._name
    ev: list[dict] = []
    f = rows[0]
    ev.append({"date": _date(f["ts"]), "kind": "start", "text": f"First commit, by {name(f['author'])}: {f['subject']}"})
    for r in sorted(rows[1:], key=lambda r: -(r["a"] + r["d"]))[:2]:
        if r["a"] + r["d"] >= 40:
            ev.append({"date": _date(r["ts"]), "kind": "big", "text": f"Largest change: +{r['a']} / −{r['d']} lines by {name(r['author'])}: {r['subject']}"})
    # who looked after it: the person with the most commits in each calendar year, reported when it changes hands
    by_year: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        by_year[_date(r["ts"])[:4]][r["author"]] += 1
    holder = None
    handovers = []
    for year in sorted(by_year):
        top, n = by_year[year].most_common(1)[0]
        if n >= 2 and holder is not None and top != holder:
            handovers.append((n - by_year[year][holder], {"date": f"{year}-01-01", "kind": "owner",
                                                         "text": f"{name(top)} became the most active author, taking over from {name(holder)}"}))
        if n >= 2:
            holder = top
    ev += [e for _, e in sorted(handovers, key=lambda x: -x[0])[:3]]      # the clearest handovers, not every yearly flip
    fixes = Counter(_date(r["ts"])[:4] for r in rows if is_fix(r["subject"] or ""))
    if fixes:
        year, n = fixes.most_common(1)[0]
        if n >= 2:
            ev.append({"date": f"{year}-12-31", "kind": "fix", "text": f"Most bug fixes in {year}: {n} of the {sum(fixes.values())} fixes this file has had"})
    gaps = sorted(((b["ts"] - a["ts"], a["ts"], b["ts"]) for a, b in zip(rows, rows[1:], strict=False)), reverse=True)
    if gaps and gaps[0][0] > 365 * DAY:
        ev.append({"date": _date(gaps[0][2]), "kind": "quiet", "text": f"Changed again after {round(gaps[0][0] / DAY / 30.4)} quiet months (since {_date(gaps[0][1])})"})
    ev.sort(key=lambda e: e["date"])
    return ev[:10]
