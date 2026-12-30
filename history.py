"""Git-history intelligence: a SQLite graph of commits, files and authors.

Mines ``git log --numstat`` into a small relational graph, then derives the
analytics that tell you where a codebase is fragile:

  * hotspots        churn (time-decayed) x coupling fan-out x ownership risk
  * co-change       files that keep appearing in the same commits (logical coupling)
  * blast radius    transitive (2-hop) coupling, with impact decaying per hop
  * ownership       per-file / per-author shares and bus factor
  * succession      single-owner files, escalated when the owner has gone quiet
  * collaboration   shortest chain of shared files connecting two authors

SQLite means zero setup (no graph server to run) and the whole thing is a single
portable file, which is what lets the CLI, web UI, PR bot and MCP server share it.
"""
from __future__ import annotations

import logging
import math
import sqlite3
import threading
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from collections.abc import Iterable

from .mining import (  # noqa: F401  (re-exported: callers import these from here)
    BOT, CONFIG_EXT, DOC_EXT, IGNORED, MODULE_ROOTS, CommitRecord, RepoError, head_files, head_sizes, is_shallow, kind_of, mine_git, module_of,
    read_sources,
)
from .deps import SUPPORTED as _DEP_EXT
from .deps import build_graph, is_supported

log = logging.getLogger("repolens.history")

HALF_LIFE_DAYS = 180.0
ACTIVE_WINDOW_DAYS = 180


SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS commits(hash TEXT PRIMARY KEY, author TEXT, ts INTEGER, subject TEXT, nfiles INTEGER, skipped INTEGER);
CREATE TABLE IF NOT EXISTS authors(email TEXT PRIMARY KEY, name TEXT, bot INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS changes(hash TEXT, path TEXT, add_ INTEGER, del_ INTEGER);
CREATE INDEX IF NOT EXISTS ix_changes_path ON changes(path);
CREATE INDEX IF NOT EXISTS ix_changes_hash ON changes(hash);
CREATE TABLE IF NOT EXISTS file_stats(
  path TEXT PRIMARY KEY, module TEXT, exist INTEGER, commits INTEGER, weight REAL, authors INTEGER,
  additions INTEGER, deletions INTEGER, first_ts INTEGER, last_ts INTEGER, bus_factor INTEGER,
  top_author TEXT, top_share REAL, fanout INTEGER, score REAL, kind TEXT);
CREATE TABLE IF NOT EXISTS coupling(a TEXT, b TEXT, shared INTEGER, degree REAL);
CREATE INDEX IF NOT EXISTS ix_coupling_a ON coupling(a);
CREATE INDEX IF NOT EXISTS ix_coupling_b ON coupling(b);
CREATE TABLE IF NOT EXISTS author_file(author TEXT, path TEXT, commits INTEGER, weight REAL);
CREATE INDEX IF NOT EXISTS ix_af_path ON author_file(path);
CREATE INDEX IF NOT EXISTS ix_af_author ON author_file(author);
CREATE TABLE IF NOT EXISTS deps(src TEXT, dst TEXT);
CREATE INDEX IF NOT EXISTS ix_deps_src ON deps(src);
CREATE INDEX IF NOT EXISTS ix_deps_dst ON deps(dst);
"""


# --------------------------------------------------------------------------- mining

def greedy_truck(owners: dict[str, set[str]], cap: int = 25) -> list[str]:
    """People to remove, most files first, until more than half of the files have no owner left."""
    total = len(owners)
    removed: list[str] = []
    alive = {p: set(o) for p, o in owners.items()}
    while total:
        orphaned = sum(1 for o in alive.values() if not o)
        if orphaned > total / 2 or len(removed) >= cap:
            break
        counts = Counter(a for o in alive.values() for a in o)
        if not counts:
            break
        best = counts.most_common(1)[0][0]
        removed.append(best)
        for o in alive.values():
            o.discard(best)
    return removed


@dataclass
class IngestStats:
    commits: int
    skipped_commits: int
    bot_commits: int
    files: int
    authors: int
    coupled_pairs: int
    seconds: float


def _day(ts: int | None) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d") if ts else ""


# --------------------------------------------------------------------------- store
class HistoryStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self._timeline_cache: tuple | None = None   # filled by timeline.timeline, keyed by what was mined
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            # Everything here is derived from git, so an old schema is simply rebuilt on next ingest.
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(file_stats)")}
            stale = bool(cols) and "kind" not in cols     # table exists but predates the current schema
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if stale or version not in (0, SCHEMA_VERSION):
                for t in ("meta", "commits", "authors", "changes", "file_stats", "coupling", "author_file"):
                    self.conn.execute(f"DROP TABLE IF EXISTS {t}")
            self.conn.executescript(SCHEMA)
            self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    # ---- ingest ------------------------------------------------------------------
    def ingest_repo(self, repo: str | Path, max_commits: int = 3000, max_files_per_commit: int = 20, rev: str = "HEAD") -> IngestStats:
        stats = self.ingest_commits(mine_git(repo, max_commits, rev), head_files(repo, rev), max_files_per_commit)
        shallow = is_shallow(repo)
        self._read_imports(repo, rev)
        with self.lock:
            # Remember the limits so the interface can say what the numbers cover.
            self.conn.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [("limit", str(max_commits)), ("max_files", str(max_files_per_commit)), ("shallow", "1" if shallow else "0")])
            self.conn.commit()
        return stats

    def _read_imports(self, repo: str | Path, rev: str) -> None:
        """Link files that import each other. A failure here must never stop the history from being usable."""
        try:
            sizes = head_sizes(repo, rev)
            wanted = [p for p, n in sizes.items() if p.endswith(_DEP_EXT) and n <= 300_000][:8000]
            edges = build_graph(read_sources(repo, rev, wanted), set(sizes))
        except Exception:
            log.warning("could not read imports for %s", repo, exc_info=True)
            return
        with self.lock:
            self.conn.execute("DELETE FROM deps")
            self.conn.executemany("INSERT INTO deps VALUES (?, ?)", sorted(edges))
            self.conn.execute("INSERT OR REPLACE INTO meta VALUES ('deps_read', '1')")
            self.conn.commit()

    def dependencies(self, path: str, limit: int = 12) -> dict:
        """What ``path`` imports and which files import it. ``read`` is false for a database made before imports were read."""
        if not self._meta_int("deps_read"):
            return {"read": False, "supported": is_supported(path), "imports": [], "imported_by": [], "imports_total": 0, "imported_by_total": 0}
        imports = [r["p"] for r in self._all("SELECT dst p FROM deps WHERE src=? ORDER BY dst", path)]
        imported_by = [r["p"] for r in self._all("SELECT src p FROM deps WHERE dst=? ORDER BY src", path)]
        return {"read": True, "supported": is_supported(path), "imports": imports[:limit], "imported_by": imported_by[:limit],
                "imports_total": len(imports), "imported_by_total": len(imported_by)}

    def ingest_commits(self, records: list[CommitRecord], head: set[str] | None = None,
                       max_files_per_commit: int = 20) -> IngestStats:
        """``records`` must be newest-first (git log order) so renames resolve to current names."""
        t0 = time.time()
        with self.lock:
            c = self.conn
            for table in ("meta", "commits", "authors", "changes", "file_stats", "coupling", "author_file"):
                c.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names, no user input
            alias: dict[str, str] = {}
            skipped = bots = 0
            # One person often commits under several addresses. Records are newest first, so the first
            # address seen for a full name (two or more words) is the one every older commit is filed under.
            canon: dict[str, str] = {}
            for rec in records:
                if " " in rec.name.strip():
                    canon.setdefault(rec.name.strip().lower(), rec.email)
            for rec in records:
                for old, new in rec.renames:
                    # A path that still exists at HEAD was not really moved away (it was split or
                    # recreated), so its older history stays with it instead of being hijacked.
                    if head and old in head:
                        continue
                    alias[old] = alias.get(new, new)
                merged: dict[str, tuple[int, int]] = {}
                for path, a, d in rec.files:
                    p = alias.get(path, path)
                    if IGNORED.search(p):
                        continue
                    pa, pd = merged.get(p, (0, 0))
                    merged[p] = (pa + a, pd + d)
                is_bot = bool(BOT.search(rec.name) or BOT.search(rec.email))
                shotgun = len(merged) > max_files_per_commit
                flag = 2 if is_bot else int(shotgun)   # 0 normal, 1 mass-edit, 2 bot
                skipped += flag == 1
                bots += flag == 2
                who = canon.get(rec.name.strip().lower(), rec.email)
                c.execute("INSERT OR IGNORE INTO commits VALUES (?,?,?,?,?,?)",
                          (rec.hash, who, rec.ts, rec.subject, len(merged), flag))
                c.execute("INSERT OR IGNORE INTO authors VALUES (?,?,?)", (who, rec.name, int(is_bot)))
                if not flag:
                    c.executemany("INSERT INTO changes VALUES (?,?,?,?)",
                                  [(rec.hash, p, a, d) for p, (a, d) in merged.items()])
            c.commit()
            pairs = self._precompute(head)
            n_files = c.execute("SELECT COUNT(*) FROM file_stats").fetchone()[0]
            n_auth = c.execute("SELECT COUNT(*) FROM authors WHERE bot=0").fetchone()[0]
            return IngestStats(len(records), skipped, bots, n_files, n_auth, pairs, round(time.time() - t0, 2))

    def _precompute(self, head: set[str] | None) -> int:
        c = self.conn
        now = int(time.time())
        # One commit with a bogus future date must not make every real commit look ancient.
        ref = min(c.execute("SELECT MAX(ts) FROM commits").fetchone()[0] or now, now + 86400)
        c.execute("INSERT OR REPLACE INTO meta VALUES ('ref_ts', ?)", (str(ref),))

        def decay(ts: int) -> float:
            return 0.5 ** (max(0, ref - ts) / 86400.0 / HALF_LIFE_DAYS)

        file_commits: Counter = Counter()
        file_weight: dict[str, float] = defaultdict(float)
        adds: Counter = Counter()
        dels: Counter = Counter()
        first: dict[str, int] = {}
        last: dict[str, int] = {}
        a_commits: dict[tuple[str, str], int] = Counter()
        a_weight: dict[tuple[str, str], float] = defaultdict(float)
        file_authors: dict[str, Counter] = defaultdict(Counter)
        by_commit: dict[str, list[str]] = defaultdict(list)

        for r in c.execute("SELECT ch.hash, ch.path, ch.add_, ch.del_, cm.author, cm.ts "
                           "FROM changes ch JOIN commits cm ON cm.hash = ch.hash"):
            p, ts, au = r["path"], r["ts"], r["author"]
            file_commits[p] += 1
            w = decay(ts)
            file_weight[p] += w
            adds[p] += r["add_"]
            dels[p] += r["del_"]
            first[p] = min(first.get(p, ts), ts)
            last[p] = max(last.get(p, ts), ts)
            a_commits[(au, p)] += 1
            a_weight[(au, p)] += w
            file_authors[p][au] += 1
            by_commit[r["hash"]].append(p)

        pair_count: Counter = Counter()
        for files in by_commit.values():
            if len(files) > 1:
                for a, b in combinations(sorted(set(files)), 2):
                    pair_count[(a, b)] += 1
        coupling_rows = []
        neighbours: dict[str, int] = Counter()
        for (a, b), n in pair_count.items():
            if n < 2:
                continue
            degree = n / ((file_commits[a] + file_commits[b]) / 2)
            coupling_rows.append((a, b, n, round(degree, 4)))
            if n >= 3 and degree >= 0.3 and (head is None or (a in head and b in head)):
                neighbours[a] += 1
                neighbours[b] += 1
        c.executemany("INSERT INTO coupling VALUES (?,?,?,?)", coupling_rows)
        c.executemany("INSERT INTO author_file VALUES (?,?,?,?)",
                      [(au, p, n, round(a_weight[(au, p)], 4)) for (au, p), n in a_commits.items()])

        rows, raws = [], {}
        for p, n in file_commits.items():
            counts = file_authors[p]
            total = sum(counts.values())
            running, bf = 0, 0
            for _, k in counts.most_common():
                running += k
                bf += 1
                if running / total > 0.5:
                    break
            top_author, top_n = counts.most_common(1)[0]
            fan = neighbours.get(p, 0)
            raw = file_weight[p] * (1 + math.log1p(fan)) * (1 + 1 / bf)
            raws[p] = raw
            exist = 1 if (not head or p in head) else 0
            rows.append([p, module_of(p), exist, n, round(file_weight[p], 4), len(counts), adds[p], dels[p],
                         first[p], last[p], bf, top_author, round(top_n / total, 4), fan, raw, kind_of(p)])
        # Normalise against code files only: a CI config bumped by a bot must not set the scale.
        code_raws = [r[-2] for r in rows if r[-1] in ("source", "test") and r[2]]
        top = max(code_raws or [r[-2] for r in rows] or [1.0]) or 1.0
        for r in rows:
            r[-2] = round(min(100.0, 100 * r[-2] / top), 2)
        c.executemany("INSERT INTO file_stats VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        c.commit()
        return len(coupling_rows)

    # ---- helpers -----------------------------------------------------------------
    def _all(self, sql: str, *args) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def _one(self, sql: str, *args) -> dict | None:
        rows = self._all(sql, *args)
        return rows[0] if rows else None

    def _count(self, sql: str, *args) -> int:
        """First column of the first row of an aggregate query, 0 when empty."""
        row = self._one(sql, *args)
        return int(next(iter(row.values()))) if row else 0

    @property
    def ref_ts(self) -> int:
        row = self._one("SELECT value FROM meta WHERE key='ref_ts'")
        return int(row["value"]) if row else int(time.time())

    def has_data(self) -> bool:
        return bool(self._one("SELECT 1 AS x FROM file_stats LIMIT 1"))

    def _name(self, email: str) -> str:
        row = self._one("SELECT name FROM authors WHERE email=?", email)
        return row["name"] if row else email

    def _present(self, row: dict) -> dict:
        row = dict(row)
        for k in ("first_ts", "last_ts"):
            if k in row:
                row[k.replace("_ts", "")] = _day(row[k])
        if "top_author" in row:
            row["top_author_name"] = self._name(row["top_author"])
        row.pop("weight", None)
        return row

    # ---- analytics ---------------------------------------------------------------
    def _meta_int(self, key: str) -> int | None:
        row = self._one("SELECT value FROM meta WHERE key=?", key)
        try:
            return int(row["value"]) if row else None
        except ValueError:
            return None

    def stats(self) -> dict:
        def one(q: str) -> int:
            return (self._one(q) or {"n": 0})["n"]

        total = one("SELECT COUNT(*) n FROM commits")
        limit = self._meta_int("limit")
        last = (self._one("SELECT MAX(ts) t FROM commits") or {}).get("t")
        return {
            "limit": limit,
            # git log stopped at the limit, so older history exists and was not read
            "truncated": limit is not None and limit > 0 and total >= limit,
            "max_files_per_commit": self._meta_int("max_files"),
            "shallow": bool(self._meta_int("shallow")),
            "days_since_last_commit": max(0, int((time.time() - last) / 86400)) if last else None,
            "commits": one("SELECT COUNT(*) n FROM commits"),
            "skipped_commits": one("SELECT COUNT(*) n FROM commits WHERE skipped=1"),
            "bot_commits": one("SELECT COUNT(*) n FROM commits WHERE skipped=2"),
            "files": one("SELECT COUNT(*) n FROM file_stats WHERE exist=1"),
            "authors": one("SELECT COUNT(*) n FROM authors WHERE bot=0"),
            "modules": one("SELECT COUNT(DISTINCT module) n FROM file_stats WHERE exist=1"),
            "coupled_pairs": one("SELECT COUNT(*) n FROM coupling WHERE shared>=3"),
            "first_commit": _day((self._one("SELECT MIN(ts) t FROM commits") or {}).get("t")),
            "last_commit": _day((self._one("SELECT MAX(ts) t FROM commits") or {}).get("t")),
            "truck_factor": self.truck_factor()["truck_factor"],
        }

    def hotspots(self, limit: int = 20, module: str | None = None, min_commits: int = 2, scope: str = "code") -> list[dict]:
        sql = "SELECT * FROM file_stats WHERE exist=1 AND commits>=?"
        if scope == "code":
            sql += " AND kind IN ('source','test')"
        args: list = [min_commits]
        if module:
            sql += " AND module=?"
            args.append(module)
        rows = self._all(sql + " ORDER BY score DESC LIMIT ?", *args, limit)
        return [self._present(r) for r in rows]

    def percentile(self, path: str) -> float | None:
        row = self._one("SELECT score FROM file_stats WHERE path=?", path)
        if not row:
            return None
        below = self._count("SELECT COUNT(*) n FROM file_stats WHERE exist=1 AND kind IN ('source','test') AND score<?", row["score"])
        total = self._count("SELECT COUNT(*) n FROM file_stats WHERE exist=1 AND kind IN ('source','test')") or 1
        return round(100 * below / total, 1)

    def neighbours(self, path: str, min_shared: int = 3, min_degree: float = 0.0, limit: int = 15) -> list[dict]:
        """Files that change in the same commits as ``path``.

        ``degree`` is symmetric: shared commits divided by the average commit count of the two files.
        ``of_file`` is the share of ``path``'s own commits in which the other file also changed."""
        # Deleted files are filtered in SQL, before LIMIT, so they cannot crowd out live ones.
        rows = self._all(
            "SELECT CASE WHEN c.a=? THEN c.b ELSE c.a END AS other, c.shared, c.degree FROM coupling c "
            "JOIN file_stats fs ON fs.path = CASE WHEN c.a=? THEN c.b ELSE c.a END AND fs.exist=1 "
            "WHERE (c.a=? OR c.b=?) AND c.shared>=? AND c.degree>=? ORDER BY c.degree DESC, c.shared DESC LIMIT ?",
            path, path, path, path, min_shared, min_degree, limit)
        own = (self._one("SELECT commits n FROM file_stats WHERE path=?", path) or {"n": 0})["n"] or 1
        return [{"path": r["other"], "shared": r["shared"], "degree": r["degree"], "of_file": round(min(1.0, r["shared"] / own), 4),
                 "module": module_of(r["other"])} for r in rows]

    def blast_radius(self, path: str, depth: int = 2, min_shared: int = 3, min_degree: float = 0.2,
                     per_node: int = 8) -> dict:
        """What else tends to change when ``path`` changes, up to ``depth`` hops. Impact decays per hop."""
        nodes: dict[str, dict] = {path: {"path": path, "depth": 0, "impact": 1.0, "module": module_of(path)}}
        edges: list[dict] = []
        frontier = [path]
        for level in range(1, depth + 1):
            nxt = []
            for src in frontier:
                for n in self.neighbours(src, min_shared, min_degree, per_node):
                    impact = round(nodes[src]["impact"] * n["degree"], 4)
                    if n["path"] not in nodes:
                        nodes[n["path"]] = {"path": n["path"], "depth": level, "impact": impact, "module": n["module"]}
                        nxt.append(n["path"])
                    elif impact > nodes[n["path"]]["impact"] and nodes[n["path"]]["depth"] == level:
                        nodes[n["path"]]["impact"] = impact
                    edges.append({"source": src, "target": n["path"], "shared": n["shared"], "degree": n["degree"], "of_file": n["of_file"]})
            frontier = nxt
        return {"root": path, "nodes": list(nodes.values()), "edges": edges}

    def ownership(self, path: str, limit: int = 8) -> list[dict]:
        rows = self._all("SELECT author, commits, weight FROM author_file WHERE path=? ORDER BY commits DESC LIMIT ?",
                         path, limit)
        total = (self._one("SELECT SUM(commits) s FROM author_file WHERE path=?", path) or {"s": 0})["s"] or 1
        wtotal = (self._one("SELECT SUM(weight) s FROM author_file WHERE path=?", path) or {"s": 0})["s"] or 1
        return [{"email": r["author"], "name": self._name(r["author"]), "commits": r["commits"],
                 "share": round(r["commits"] / total, 3), "recent_share": round(r["weight"] / wtotal, 3)} for r in rows]

    def activity(self, path: str | None = None) -> list[dict]:
        if path:
            rows = self._all("SELECT strftime('%Y-%m', cm.ts, 'unixepoch') m, COUNT(*) n FROM changes ch "
                             "JOIN commits cm ON cm.hash=ch.hash WHERE ch.path=? GROUP BY m ORDER BY m", path)
        else:
            rows = self._all("SELECT strftime('%Y-%m', ts, 'unixepoch') m, COUNT(*) n FROM commits GROUP BY m ORDER BY m")
        return [{"month": r["m"], "commits": r["n"]} for r in rows]

    def file_detail(self, path: str) -> dict | None:
        row = self._one("SELECT * FROM file_stats WHERE path=?", path)
        if not row:
            return None
        recent = self._all(
            "SELECT cm.hash, cm.subject, cm.ts, cm.author FROM changes ch JOIN commits cm ON cm.hash=ch.hash "
            "WHERE ch.path=? ORDER BY cm.ts DESC LIMIT 6", path)
        return {
            **self._present(row),
            "percentile": self.percentile(path),
            "coupled": self.neighbours(path, min_shared=3, min_degree=0.1, limit=12),
            "owners": self.ownership(path),
            "activity": self.activity(path),
            "recent_commits": [{"hash": r["hash"][:8], "subject": r["subject"], "date": _day(r["ts"]),
                                "author": self._name(r["author"])} for r in recent],
        }

    def authors(self, limit: int = 50) -> list[dict]:
        rows = self._all(
            "SELECT a.email, a.name, COUNT(DISTINCT c.hash) commits, MAX(c.ts) last_ts, MIN(c.ts) first_ts "
            "FROM authors a JOIN commits c ON c.author=a.email WHERE a.bot=0 GROUP BY a.email ORDER BY commits DESC LIMIT ?", limit)
        ref = self.ref_ts
        out = []
        for r in rows:
            files = (self._one("SELECT COUNT(*) n FROM author_file WHERE author=?", r["email"]) or {"n": 0})["n"]
            out.append({"email": r["email"], "name": r["name"], "commits": r["commits"], "files": files,
                        "first": _day(r["first_ts"]), "last": _day(r["last_ts"]),
                        "active": (ref - r["last_ts"]) / 86400 <= ACTIVE_WINDOW_DAYS})
        return out

    def author_detail(self, email: str) -> dict | None:
        a = next((x for x in self.authors(10_000) if x["email"] == email), None)
        if not a:
            return None
        files = self._all(
            "SELECT af.path, af.commits, fs.score, fs.bus_factor, fs.top_author, fs.kind FROM author_file af "
            "JOIN file_stats fs ON fs.path=af.path WHERE af.author=? AND fs.exist=1 ORDER BY af.commits DESC LIMIT 15", email)
        owned = self._count("SELECT COUNT(*) n FROM file_stats WHERE top_author=? AND exist=1 AND top_share>=0.5", email)
        return {**a, "owned_files": owned, "top_files": files, "modules": self._author_modules(email)}

    def _author_modules(self, email: str) -> list[dict]:
        rows = self._all("SELECT fs.module m, SUM(af.commits) n FROM author_file af JOIN file_stats fs ON fs.path=af.path "
                         "WHERE af.author=? AND fs.exist=1 GROUP BY m ORDER BY n DESC LIMIT 8", email)
        return [{"module": r["m"], "commits": r["n"]} for r in rows]

    def truck_factor(self) -> dict:
        """Fewest authors whose departure leaves more than half the files with no owner.

        An owner of a file is its top author, or anyone with at least 30% of its commits."""
        owners: dict[str, set[str]] = defaultdict(set)
        totals = {r["path"]: r["s"] for r in self._all("SELECT path, SUM(commits) s FROM author_file GROUP BY path")}
        top = {r["path"]: r["top_author"] for r in self._all("SELECT path, top_author FROM file_stats WHERE exist=1")}
        for r in self._all("SELECT af.path, af.author, af.commits FROM author_file af "
                           "JOIN file_stats fs ON fs.path=af.path WHERE fs.exist=1"):
            if r["commits"] / totals[r["path"]] >= 0.3 or r["author"] == top.get(r["path"]):
                owners[r["path"]].add(r["author"])
        total_files = len(owners)
        if not total_files:
            return {"truck_factor": 0, "critical_authors": [], "files": 0}
        removed = greedy_truck(owners)
        return {"truck_factor": len(removed),
                "critical_authors": [{"email": e, "name": self._name(e)} for e in removed],
                "files": total_files}

    def departure(self, emails: Iterable[str]) -> dict:
        """What happens to the code if these people leave: files nobody active would know, and who could take over.

        Uses the same notion of owner as ``truck_factor`` (a file's top author, or anyone with at least
        30% of its commits). A file is *orphaned* when no active owner remains."""
        leaving = {e.lower() for e in emails}
        active = {a["email"] for a in self.authors(10_000) if a["active"]}
        totals = {r["path"]: r["s"] for r in self._all("SELECT path, SUM(commits) s FROM author_file GROUP BY path")}
        meta = {r["path"]: r for r in self._all("SELECT path, module, score, kind, top_author FROM file_stats WHERE exist=1")}
        owners: dict[str, set[str]] = defaultdict(set)
        by_author: dict[str, Counter] = defaultdict(Counter)
        for r in self._all("SELECT af.path, af.author, af.commits FROM author_file af JOIN file_stats fs ON fs.path=af.path WHERE fs.exist=1"):
            m = meta[r["path"]]
            by_author[r["path"]][r["author"]] = r["commits"]
            if r["commits"] / totals[r["path"]] >= 0.3 or r["author"] == m["top_author"]:
                owners[r["path"]].add(r["author"])
        code = {p for p, m in meta.items() if m["kind"] in ("source", "test")}
        affected, orphaned, fragile = [], [], []
        orphaned_now = sum(1 for p in code if not (owners[p] & active))
        for p in code:
            mine = owners[p] & leaving
            if not mine:
                continue
            before = owners[p] & active
            left = (owners[p] - leaving) & active
            row = {"path": p, "module": meta[p]["module"], "risk": round(meta[p]["score"]), "kind": meta[p]["kind"],
                   "share": round(sum(by_author[p][e] for e in mine) / totals[p], 2)}
            affected.append(row)
            if before and not left:          # somebody active knew it before, nobody will after
                orphaned.append(row)
            elif len(before) >= 2 and len(left) == 1:
                fragile.append(row)
        orphaned.sort(key=lambda r: -r["risk"])
        # Who could take over: the active people left with the most commits on each orphaned file.
        heirs: dict[str, dict] = {}
        unclaimed = 0
        for row in orphaned:
            cands = [(c, e) for e, c in by_author[row["path"]].items() if e in active and e not in leaving]
            if cands:
                c, e = max(cands)
                h = heirs.setdefault(e, {"email": e, "name": self._name(e), "files": [], "count": 0})
                h["count"] += 1
                if len(h["files"]) < 4:
                    h["files"].append(row["path"])
            else:
                unclaimed += 1
        modules: dict[str, dict] = {}
        for p in code:
            mm = modules.setdefault(meta[p]["module"], {"module": meta[p]["module"], "files": 0, "orphaned": 0})
            mm["files"] += 1
        for r in orphaned:
            modules[r["module"]]["orphaned"] += 1
        hit = sorted((m for m in modules.values() if m["orphaned"]), key=lambda m: (-m["orphaned"] / m["files"], -m["orphaned"]))[:6]
        total_risk = sum(meta[p]["score"] for p in code) or 1
        return {"people": [{"email": e, "name": self._name(e)} for e in sorted(leaving)],
                "files_total": len(code), "files_owned": len(affected), "orphaned": len(orphaned), "fragile": len(fragile),
                "already_without_owner": orphaned_now,
                "already_gone": [e for e in sorted(leaving) if e not in active],
                "orphaned_share": round(len(orphaned) / len(code), 3) if code else 0.0,
                "risk_share": round(sum(r["risk"] for r in orphaned) / total_risk, 3),
                "top_orphaned": orphaned[:15], "modules": [{**m, "share": round(m["orphaned"] / m["files"], 2)} for m in hit],
                "handover": sorted(heirs.values(), key=lambda h: -h["count"])[:4], "unclaimed": unclaimed}

    def succession_risk(self, limit: int = 20, min_commits: int = 4) -> list[dict]:
        """Files with effectively one owner, escalated when that owner is no longer active."""
        ref = self.ref_ts
        out = []
        for r in self._all("SELECT * FROM file_stats WHERE exist=1 AND kind IN ('source','test') AND bus_factor=1 AND top_share>=0.8 AND commits>=? "
                           "ORDER BY score DESC LIMIT ?", min_commits, 5000):
            # Activity comes from ALL commits: mass-reformat commits are excluded from file
            # changes, but the person who made them is still plainly around.
            last = self._one("SELECT MAX(ts) t FROM commits WHERE author=?", r["top_author"])
            owner_last = (last or {}).get("t") or r["last_ts"]
            inactive = (ref - owner_last) / 86400 > ACTIVE_WINDOW_DAYS
            risk = round(r["score"] * (1.0 if inactive else 0.6), 1)
            out.append({**self._present(r), "owner_active": not inactive, "owner_last_active": _day(owner_last),
                        "risk": risk, "orphaned": inactive})
        out.sort(key=lambda x: -x["risk"])
        return out[:limit]

    def collaboration_path(self, a: str, b: str, max_hops: int = 5) -> dict:
        """Shortest chain of authors linked by files they have both modified."""
        if a == b:
            return {"found": True, "path": [{"email": a, "name": self._name(a)}], "links": []}
        file_authors: dict[str, set[str]] = defaultdict(set)
        author_files: dict[str, set[str]] = defaultdict(set)
        for r in self._all("SELECT af.author, af.path FROM author_file af JOIN file_stats fs ON fs.path=af.path WHERE fs.exist=1"):
            file_authors[r["path"]].add(r["author"])
            author_files[r["author"]].add(r["path"])
        if a not in author_files or b not in author_files:
            return {"found": False, "path": [], "links": []}
        prev: dict[str, str] = {a: ""}
        q = deque([(a, 0)])
        while q:
            cur, d = q.popleft()
            if cur == b or d >= max_hops:
                continue
            for f in author_files[cur]:
                for nb in file_authors[f]:
                    if nb not in prev:
                        prev[nb] = cur
                        q.append((nb, d + 1))
        if b not in prev:
            return {"found": False, "path": [], "links": []}
        chain = [b]
        while chain[-1] != a:
            chain.append(prev[chain[-1]])
        chain.reverse()
        links = []
        for x, y in zip(chain, chain[1:], strict=False):
            shared = sorted(author_files[x] & author_files[y],
                            key=lambda p: -(self._one("SELECT score s FROM file_stats WHERE path=?", p) or {"s": 0})["s"])
            links.append({"from": x, "to": y, "files": shared[:4], "shared_count": len(shared)})
        return {"found": True, "path": [{"email": e, "name": self._name(e)} for e in chain], "links": links}

    def modules(self) -> list[dict]:
        return self._all(
            "SELECT module, COUNT(*) files, SUM(commits) commits, ROUND(AVG(score),1) avg_score, ROUND(MAX(score),1) max_score "
            "FROM file_stats WHERE exist=1 AND kind IN ('source','test') GROUP BY module ORDER BY commits DESC")

    def module_coupling(self, min_shared: int = 3, limit: int = 40) -> dict:
        pairs: Counter = Counter()
        live = {r["path"] for r in self._all("SELECT path FROM file_stats WHERE exist=1 AND kind IN ('source','test')")}
        for r in self._all("SELECT a, b, shared FROM coupling WHERE shared>=?", min_shared):
            if r["a"] not in live or r["b"] not in live:      # deleted files and config churn are not architecture
                continue
            ma, mb = module_of(r["a"]), module_of(r["b"])
            if ma != mb:
                pairs[tuple(sorted((ma, mb)))] += r["shared"]
        mods = {m["module"]: m for m in self.modules()}
        top = pairs.most_common(limit)
        names = {n for (a, b), _ in top for n in (a, b)}
        return {"nodes": [{"module": n, **mods.get(n, {})} for n in sorted(names)],
                "edges": [{"source": a, "target": b, "weight": w} for (a, b), w in top]}

    def search(self, q: str, limit: int = 15) -> dict:
        esc = q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{esc}%"
        files = self._all("SELECT path, module, score, commits FROM file_stats WHERE exist=1 AND lower(path) LIKE ? ESCAPE '\\' "
                          "ORDER BY score DESC LIMIT ?", like, limit)
        authors = self._all("SELECT a.email, a.name FROM authors a WHERE lower(a.name) LIKE ? ESCAPE '\\' OR a.email LIKE ? ESCAPE '\\' LIMIT ?",
                            like, like, limit)
        return {"files": files, "authors": authors}

    def recent_fixes(self, path: str, limit: int = 3) -> list[dict]:
        """The latest commits touching ``path`` whose subject reads as a bug fix, newest first."""
        from .risk_model import is_fix

        rows = self._all("SELECT c.hash, c.subject, c.ts, c.author FROM commits c JOIN changes ch ON ch.hash=c.hash "
                         "WHERE ch.path=? AND c.skipped=0 ORDER BY c.ts DESC LIMIT 300", path)
        return [{"hash": r["hash"][:7], "subject": r["subject"], "ts": r["ts"], "author": self._name(r["author"])}
                for r in rows if is_fix(r["subject"] or "")][:limit]

    def likely_experts(self, paths: Iterable[str], limit: int = 2) -> list[dict]:
        """Currently-active contributors with the most recent history on ``paths``."""
        active = {a["email"] for a in self.authors(10_000) if a["active"]}
        scores: Counter = Counter()
        for p in paths:
            for o in self.ownership(p, limit=4):
                if o["email"] in active:
                    scores[o["email"]] += o["recent_share"]
        return [{"email": e, "name": self._name(e), "score": round(s, 2)} for e, s in scores.most_common(limit)]

    # ---- PR-time signals -----------------------------------------------------------
    def review_signals(self, changed: Iterable[str], pr_author: str | None = None) -> dict:
        """History-aware facts for a pull request: missing co-changes, reviewers, hotspots, ownership."""
        changed = [p for p in dict.fromkeys(changed)]
        known = [p for p in changed if self._one("SELECT 1 x FROM file_stats WHERE path=?", p)]
        changed_set = set(changed)

        missing: dict[str, dict] = {}
        for p in known:
            for n in self.neighbours(p, min_shared=4, min_degree=0.5, limit=10):
                if n["path"] in changed_set:
                    continue
                cur = missing.get(n["path"])
                if not cur or n["degree"] > cur["degree"]:
                    missing[n["path"]] = {"path": n["path"], "because_of": p, "shared": n["shared"], "degree": n["degree"], "of_file": n["of_file"]}
        missing_list = sorted(missing.values(), key=lambda x: -x["degree"])[:5]

        reviewers: Counter = Counter()
        why: dict[str, list[str]] = defaultdict(list)
        for p in known:
            for r in self._all("SELECT author, weight FROM author_file WHERE path=? ORDER BY weight DESC LIMIT 3", p):
                if pr_author and r["author"] == pr_author.lower():
                    continue
                reviewers[r["author"]] += r["weight"]
                why[r["author"]].append(p)
        suggested = [{"email": e, "name": self._name(e), "files": why[e][:3], "score": round(s, 2)}
                     for e, s in reviewers.most_common(3)]

        hot, fragile = [], []
        for p in known:
            fs = self._one("SELECT * FROM file_stats WHERE path=?", p)
            if fs is None:
                continue
            if fs["exist"] and fs["score"] >= 40 and fs["commits"] >= 5:
                hot.append({"path": p, "score": fs["score"], "commits": fs["commits"], "fanout": fs["fanout"]})
            if fs["exist"] and fs["bus_factor"] == 1 and fs["top_share"] >= 0.8 and fs["commits"] >= 5:
                fragile.append({"path": p, "owner": self._name(fs["top_author"]), "share": fs["top_share"]})
        hot.sort(key=lambda x: -x["score"])
        return {"known_files": len(known), "total_files": len(changed), "missing_cochange": missing_list,
                "suggested_reviewers": suggested, "hotspots_touched": hot[:5], "single_owner": fragile[:5]}
