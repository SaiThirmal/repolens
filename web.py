"""Dashboard API + static UI.

Every endpoint is read-only over the SQLite history store, except ``/api/review``
and ``/api/ask`` which run the agents on caller-supplied input.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agents import answer_question, explain_file, repo_brief, review_diff
from .agents.preflight import preflight
from .history import HistoryStore
from .index import CodeIndex
from .llm import LLM, OfflineLLM
from .plans import Entitlements, FeatureLocked, entitlements_for
from .risk_model import forecast
from .timeline import file_story, timeline

STATIC = Path(__file__).parent / "static"
MAX_DIFF_BYTES = 400_000


class ReviewRequest(BaseModel):
    diff: str = Field(min_length=1, max_length=MAX_DIFF_BYTES)
    pr_author: str | None = None


class PreflightRequest(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=25)


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)


@dataclass
class RepoCtx:
    """Everything the analytics endpoints need for one repository."""
    store: HistoryStore
    index: CodeIndex | None
    name: str


def build_router(get_ctx: Callable[..., RepoCtx], llm: LLM, prefix: str = "/api", ent: Entitlements | None = None) -> APIRouter:
    """Analytics endpoints. ``get_ctx`` is a FastAPI dependency that picks the repository for a request
    (a fixed one for single-repo use, or by the ``{slug}`` path parameter in a workspace)."""
    r = APIRouter(prefix=prefix)
    ent = ent or entitlements_for("open")

    def need(feature: str) -> None:
        try:
            ent.require(feature)
        except FeatureLocked as exc:
            raise HTTPException(402, str(exc)) from None

    def need_data(c: RepoCtx) -> None:
        if not c.store.has_data():
            raise HTTPException(503, "No history loaded for this repository yet.")

    @r.get("/health")
    def health(c: RepoCtx = Depends(get_ctx)) -> dict:
        return {"status": "ok", "repo": c.name, "has_history": c.store.has_data(), "llm": llm.online,
                "code_index": c.index is not None}

    @r.get("/overview")
    def overview(c: RepoCtx = Depends(get_ctx)) -> dict:
        need_data(c)
        return {"repo": c.name, **repo_brief(c.store), "activity": c.store.activity()}

    @r.get("/treemap")
    def treemap(limit: int = Query(450, ge=1, le=1500), scope: str = "code", c: RepoCtx = Depends(get_ctx)) -> dict:
        need_data(c)
        kinds = "" if scope == "all" else "AND kind IN ('source','test') "
        rows = c.store._all("SELECT path, module, commits, score, bus_factor, fanout, kind FROM file_stats "  # noqa: S608 - `kinds` is a constant chosen by scope
                          f"WHERE exist=1 {kinds}ORDER BY commits DESC LIMIT ?", limit)
        return {"files": rows, "scope": scope}

    @r.get("/hotspots")
    def hotspots(limit: int = Query(20, ge=1, le=200), module: str | None = None, scope: str = "code", c: RepoCtx = Depends(get_ctx)) -> list[dict]:
        need_data(c)
        return c.store.hotspots(limit, module, scope=scope)

    @r.get("/file")
    def file(path: str, c: RepoCtx = Depends(get_ctx)) -> dict:
        need_data(c)
        d = c.store.file_detail(path)
        if not d:
            raise HTTPException(404, f"No history for {path}. It may be new, ignored (lockfile, minified) or outside the mined commits.")
        d["deps"] = c.store.dependencies(path)
        if ent.allows("prediction"):
            fc = forecast(c.store)
            if fc.usable and path in fc.files:
                p, why = fc.files[path]
                d["forecast"] = {"probability": round(p, 3), "riskier_than": round(fc.rank(path) or 0, 3), "why": [x for x, _ in why],
                                 "recent_fixes": c.store.recent_fixes(path, 3)}
        return d

    @r.get("/blast")
    def blast(path: str, depth: int = Query(2, ge=1, le=3), min_degree: float = Query(0.2, ge=0.0, le=1.0), c: RepoCtx = Depends(get_ctx)) -> dict:
        need_data(c)
        return c.store.blast_radius(path, depth=depth, min_degree=min_degree)

    @r.get("/forecast")
    def bug_forecast(limit: int = Query(15, ge=1, le=100), c: RepoCtx = Depends(get_ctx)) -> dict:
        """Which files are likely to need a bug fix in the next 90 days, and how well that has worked on this repository."""
        need("prediction")
        need_data(c)
        fc = forecast(c.store)
        ranked = sorted(fc.files.items(), key=lambda kv: -kv[1][0])[:limit] if fc.usable else []
        pre = fc.pretrained or {}
        return {"usable": fc.usable, "assessment": fc.assessment,
                "files": [{"path": p, "probability": round(v[0], 3), "why": [d for d, _ in v[1]]} for p, v in ranked],
                "pretrained": {k: pre[k] for k in ("trained", "repos", "mean_auc", "mean_baseline_auc", "mean_top10_lift", "mean_baseline_top10_lift", "repos_beaten", "repos_tested") if k in pre}}

    @r.post("/preflight")
    def preflight_post(req: PreflightRequest, c: RepoCtx = Depends(get_ctx)) -> dict:
        need("preflight")
        need_data(c)
        return preflight(c.store, req.paths)

    @r.get("/leave")
    def leave(who: list[str] = Query(...), c: RepoCtx = Depends(get_ctx)) -> dict:
        """What the code looks like if these people left."""
        need("simulator")
        need_data(c)
        if not 1 <= len(who) <= 5:
            raise HTTPException(422, "Name between one and five people.")
        return c.store.departure(w.lower() for w in who)

    @r.get("/timeline")
    def over_time(c: RepoCtx = Depends(get_ctx)) -> dict:
        """The repository quarter by quarter: activity, bug fixes, truck factor and who is still around."""
        need("timeline")
        need_data(c)
        return timeline(c.store)

    @r.get("/story")
    def story(path: str, c: RepoCtx = Depends(get_ctx)) -> dict:
        need("timeline")
        need_data(c)
        return {"events": file_story(c.store, path)}

    @r.get("/explain")
    def explain(path: str, c: RepoCtx = Depends(get_ctx)) -> dict:
        need_data(c)
        e = explain_file(c.store, path, llm)
        if not e:
            raise HTTPException(404, f"No history for {path}.")
        return e

    @r.get("/people")
    def people(c: RepoCtx = Depends(get_ctx)) -> dict:
        need_data(c)
        return {"authors": c.store.authors(1000), "total_authors": c.store.stats()["authors"], "truck": c.store.truck_factor(),
                "succession": c.store.succession_risk(12)}

    @r.get("/person")
    def person(email: str, c: RepoCtx = Depends(get_ctx)) -> dict:
        need_data(c)
        d = c.store.author_detail(email.lower())
        if not d:
            raise HTTPException(404, f"No author with email {email}.")
        return d

    @r.get("/collab")
    def collab(a: str, b: str, c: RepoCtx = Depends(get_ctx)) -> dict:
        need_data(c)
        return c.store.collaboration_path(a.lower(), b.lower())

    @r.get("/modules")
    def modules(c: RepoCtx = Depends(get_ctx)) -> dict:
        need_data(c)
        return {"modules": c.store.modules(), "coupling": c.store.module_coupling()}

    @r.get("/search")
    def search(q: str = Query(min_length=1, max_length=80), c: RepoCtx = Depends(get_ctx)) -> dict:
        need_data(c)
        return c.store.search(q)

    @r.post("/review")
    def review(req: ReviewRequest, c: RepoCtx = Depends(get_ctx)) -> dict:
        res = review_diff(req.diff, c.index, llm, c.store if c.store.has_data() else None, req.pr_author)
        return {
            "risk_level": res.risk_level, "risk_score": res.risk_score, "summary": res.summary,
            "files": len(res.files), "additions": res.additions, "deletions": res.deletions,
            "findings": [f.__dict__ for f in res.findings],
            "blast_radius": [{"symbol": b.symbol, "defined_in": b.defined_in,
                              "references": [{"path": p, "line": n} for p, n, _ in b.references]} for b in res.blast_radius],
            "untested": res.untested, "signals": res.signals, "llm_used": res.llm_used, "preflight": res.preflight,
        }

    @r.post("/ask")
    def ask(req: AskRequest, c: RepoCtx = Depends(get_ctx)) -> dict:
        if c.index is None:
            raise HTTPException(503, "Code search is not available for this repository.")
        res = answer_question(req.question, c.index, llm, history=c.store if c.store.has_data() else None)
        return {"answer": res.answer, "citations": res.citations, "grounded": res.grounded, "history": res.history,
                "llm_used": res.llm_used, "kind": res.kind, "sources": res.sources, "followups": res.followups}

    @r.get("/ask/starters")
    def starters(c: RepoCtx = Depends(get_ctx)) -> dict:
        """Questions worth asking about this repository, built from what it actually contains."""
        out = ["What does this project do?"]
        if c.store.has_data():
            hot = c.store.hotspots(1)
            out.append("Where is the riskiest code, and why?")
            mods = [m["module"] for m in c.store.modules() if m["module"] not in ("(root)", "")][:2]
            out += [f"How does {m} work?" for m in mods]
            if hot:
                out.append(f"Who knows {hot[0]['path'].rsplit('/', 1)[-1]} best?")
        return {"questions": out[:5]}

    return r


def mount_ui(app) -> None:
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    def home() -> FileResponse:
        return FileResponse(STATIC / "index.html")


def empty_store() -> tuple[HistoryStore, None, LLM]:
    return HistoryStore(), None, OfflineLLM()
