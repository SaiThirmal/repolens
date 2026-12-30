"""Command line interface: run every agent locally, no server required."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from .agents import answer_question, review_diff, triage_issue
from .config import Settings
from .history import HistoryStore, RepoError
from .index import CodeIndex
from .llm import make_llm
from .text import plural


def _read(path: str) -> str:
    return sys.stdin.read() if path == "-" else open(path, encoding="utf-8").read()


def cmd_review(args: argparse.Namespace, s: Settings) -> int:
    if args.pr:
        from .github import GitHubClient

        repo, _, num = args.pr.partition("#")
        diff = GitHubClient(s.github_token, api_url=s.github_api_url).get_pr_diff(repo, int(num))
    else:
        diff = _read(args.diff)
    index = CodeIndex.from_directory(args.repo, s.max_index_files) if args.repo else None
    history = HistoryStore(args.db) if Path(args.db).exists() else None
    result = review_diff(diff, index, make_llm(s), history if history and history.has_data() else None)
    if args.json:
        print(json.dumps({"risk": result.risk_level, "score": result.risk_score,
                          "findings": [f.__dict__ for f in result.findings]}, indent=2))
    else:
        print(result.to_markdown())
    # Non-zero exit lets CI fail the build on critical findings.
    return 1 if args.fail_on_critical and result.risk_level == "critical" else 0


def cmd_triage(args: argparse.Namespace, s: Settings) -> int:
    issue = json.loads(_read(args.issue))
    existing = json.loads(_read(args.existing)) if args.existing else []
    index = CodeIndex.from_directory(args.repo, s.max_index_files) if args.repo else None
    result = triage_issue(issue["title"], issue.get("body", ""), existing, index, make_llm(s), issue.get("number"))
    print(result.to_markdown())
    return 0


def cmd_ask(args: argparse.Namespace, s: Settings) -> int:
    index = CodeIndex.from_directory(args.repo, s.max_index_files)
    result = answer_question(args.question, index, make_llm(s))
    print(result.answer)
    if result.sources:
        print("\nSources:")
        for src in result.sources:
            print(f"  {src['path']}:{src['start']}-{src['end']}")
    if result.followups:
        print("\nAsk next:")
        for q in result.followups:
            print(f"  {q}")
    if not result.grounded:
        print("\n(warning: some references could not be verified)", file=sys.stderr)
    return 0


def _open_store(args: argparse.Namespace) -> "HistoryStore":
    from .history import HistoryStore

    store = HistoryStore(args.db)
    if not store.has_data():
        sys.exit(f"No history in {args.db}. Run: repolens ingest <repo> --db {args.db}")
    return store


def cmd_ingest(args: argparse.Namespace, s: Settings) -> int:
    from .history import HistoryStore

    st = HistoryStore(args.db).ingest_repo(args.repo, args.max_commits, args.max_files_per_commit, args.rev)
    print(json.dumps(st.__dict__, indent=2))
    return 0


def cmd_init(args: argparse.Namespace, s: Settings) -> int:
    from .init import run_init

    root, steps = run_init(args.repo, ingest=not args.no_ingest, ask_on=args.ask_on == "review_first", pre_commit=args.pre_commit,
                           action=args.action, dry_run=args.dry_run, max_commits=args.max_commits)
    print(f"{'Would set up' if args.dry_run else 'Set up'} RepoLens in {root}")
    for line in steps:
        print(f"  - {line}")
    if not args.dry_run:
        print("\nNext: ask your first question with `repolens hotspots`, or open the dashboard with `repolens serve`.\n"
              "Run `repolens ingest .` now and then so the history stays current."
              + ("" if args.action else "\nTo comment on pull requests too, run `repolens init --action OWNER/REPO@VERSION` (where this project is hosted)."))
    return 0


def cmd_hotspots(args: argparse.Namespace, s: Settings) -> int:
    rows = _open_store(args).hotspots(args.limit, args.module, scope="all" if args.all_files else "code")
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print(f"{'score':>5}  {'commits':>7}  {'coupled':>7}  {'bus':>3}  file")
        for r in rows:
            print(f"{r['score']:5.0f}  {r['commits']:7d}  {r['fanout']:7d}  {r['bus_factor']:3d}  {r['path']}")
    return 0


def cmd_blast(args: argparse.Namespace, s: Settings) -> int:
    br = _open_store(args).blast_radius(args.path, depth=args.depth)
    if args.json:
        print(json.dumps(br, indent=2))
    else:
        for n in sorted(br["nodes"], key=lambda n: (n["depth"], -n["impact"])):
            print(f"{'  ' * n['depth']}{n['path']}  (impact {n['impact']:.0%})")
    return 0


def cmd_deps(args: argparse.Namespace, s: Settings) -> int:
    d = _open_store(args).dependencies(args.path, limit=500)
    if args.json:
        print(json.dumps(d, indent=2))
        return 0
    if not d["read"]:
        print("Imports have not been read for this database. Run `repolens ingest .` again.", file=sys.stderr)
        return 1
    if not d["supported"]:
        print("Imports are read for Python, JavaScript and TypeScript files only.", file=sys.stderr)
        return 1
    print(f"{args.path} imports {plural(d['imports_total'], 'file')}" + (":" if d["imports"] else "."))
    for p in d["imports"]:
        print(f"  {p}")
    print(f"\nImported by {plural(d['imported_by_total'], 'file')}" + (":" if d["imported_by"] else "."))
    for p in d["imported_by"]:
        print(f"  {p}")
    return 0


def cmd_owners(args: argparse.Namespace, s: Settings) -> int:
    for o in _open_store(args).ownership(args.path):
        print(f"{o['share']:5.0%}  {o['name']} <{o['email']}>  ({plural(o['commits'], 'commit')})")
    return 0


def cmd_explain(args: argparse.Namespace, s: Settings) -> int:
    from .agents import explain_file

    e = explain_file(_open_store(args), args.path, make_llm(s))
    print(e["explanation"] if e else f"No history for {args.path}")
    return 0 if e else 1


def cmd_serve(args: argparse.Namespace, s: Settings) -> int:
    import uvicorn

    from .server import create_app

    from .hardening import LOOPBACK_HOSTS, configure_logging, is_loopback, parse_tokens

    configure_logging(s)
    if not is_loopback(args.host) and not parse_tokens(s.auth_token) and not args.insecure_no_auth:
        print("repolens: refusing to listen on a non-loopback address without authentication.\n"
              "  Set REPOLENS_AUTH_TOKEN to a long random value (e.g. `openssl rand -hex 32`),\n"
              "  or pass --insecure-no-auth if a trusted proxy already protects this port.", file=sys.stderr)
        return 2
    if not s.allowed_hosts and is_loopback(args.host):
        s.allowed_hosts = list(LOOPBACK_HOSTS)      # blocks DNS-rebinding against the local dashboard
    from .workspace import Workspace, WorkspaceError

    s.home = args.home or s.home or str(Path.home() / ".repolens")
    s.max_commits = args.max_commits
    if s.allow_local_paths is None:      # folders on the server's own disk: fine on your laptop, off on a shared host
        s.allow_local_paths = is_loopback(args.host)
    ws = Workspace(s.home, s)
    if args.repo:
        try:
            entry = ws.add(args.repo, trusted_local=True)
            if args.reingest and entry.status == "ready":
                ws.refresh(entry.slug)
        except WorkspaceError as exc:
            print(f"repolens: {exc}", file=sys.stderr)
            return 2
    wildcard = {"0.0.0.0", "::"}  # noqa: S104 - only used to print a clickable address
    shown = "localhost" if args.host in wildcard else args.host
    print(f"RepoLens is running at http://{shown}:{args.port}   (data in {s.home})", file=sys.stderr)
    uvicorn.run(create_app(s, workspace=ws), host=args.host, port=args.port,
                access_log=False, server_header=False, proxy_headers=s.trust_proxy,
                forwarded_allow_ips="*" if s.trust_proxy else "127.0.0.1", log_config=None,
                timeout_keep_alive=15, timeout_graceful_shutdown=20)
    return 0


def cmd_mcp(args: argparse.Namespace, s: Settings) -> int:
    from .mcp import McpServer, serve_stdio

    store = _open_store(args)
    index = CodeIndex.from_directory(args.repo, s.max_index_files) if args.repo else None
    print("RepoLens MCP server ready on stdio", file=sys.stderr)   # stdout is reserved for the protocol
    serve_stdio(McpServer(store, index, make_llm(s)))
    return 0


def _git_out(repo: str, *args: str) -> str:
    import subprocess

    try:
        return subprocess.run(["git", "-c", "core.quotepath=false", "-C", repo, *args], capture_output=True, text=True, check=True, encoding="utf-8", errors="replace").stdout
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        raise SystemExit(f"Could not run git in {repo}: {getattr(e, 'stderr', '') or e}") from None


def cmd_comment(args: argparse.Namespace, s: Settings) -> int:
    """Create or update the one RepoLens comment on a pull request. Never fails the build when it cannot post."""
    from .github import GitHubClient

    body = _read(args.file)
    marker = s.bot_marker
    if marker not in body:
        body = marker + "\n" + body
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(body.replace(marker, "") + "\n")
    if not s.github_token:
        print("No GITHUB_TOKEN: the review is in the job summary only.", file=sys.stderr)
        return 0
    try:
        GitHubClient(s.github_token, api_url=s.github_api_url).upsert_comment(args.repo, args.pr, body, marker)
        print(f"Commented on {args.repo}#{args.pr}")
    except Exception as exc:      # fork PRs get a read-only token; that is not a reason to fail CI
        print(f"Could not post the comment ({type(exc).__name__}); the review is in the job summary.", file=sys.stderr)
    return 0


def cmd_hook(args: argparse.Namespace, s: Settings) -> int:
    """Claude Code PreToolUse hook: tell the agent what the history says about a file before it edits it.

    Reads the hook JSON on stdin and prints hook JSON on stdout. It never blocks an edit unless asked to
    (--ask-on) and any problem leaves the edit untouched."""
    try:
        from .agents.preflight import agent_context, preflight

        payload = json.loads(sys.stdin.read() or "{}")
        ti = payload.get("tool_input") or {}
        target = ti.get("file_path") or ti.get("notebook_path")
        if payload.get("tool_name") not in ("Edit", "Write", "MultiEdit", "NotebookEdit") or not isinstance(target, str):
            return 0
        cwd = payload.get("cwd") or os.getcwd()
        root = _git_out(cwd, "rev-parse", "--show-toplevel").strip()
        db = Path(args.db) if os.path.isabs(args.db) else Path(root) / args.db
        rel = os.path.relpath(os.path.realpath(target), os.path.realpath(root))
        if not db.exists() or rel.startswith(".."):
            return 0
        tag = hashlib.sha256(f"{payload.get('session_id')}|{root}".encode()).hexdigest()[:16]
        key = Path(tempfile.gettempdir()) / f"repolens-hook-{tag}.txt"
        seen = set(key.read_text(encoding="utf-8").splitlines()) if key.exists() else set()
        if rel in seen:
            return 0
        out = preflight(HistoryStore(db), [rel])
        if out["verdict"] == "proceed" or not out["files"][0]["known"]:
            return 0
        with open(key, "a", encoding="utf-8") as fh:
            fh.write(rel + "\n")
        spec: dict = {"hookEventName": "PreToolUse", "additionalContext": agent_context(out)}
        if args.ask_on == "review_first" and out["verdict"] == "review_first":
            spec.update(permissionDecision="ask", permissionDecisionReason=out["summary"])
        print(json.dumps({"hookSpecificOutput": spec}))
    except SystemExit:
        pass
    except Exception as exc:       # a hook must never get in the way of the work
        print(f"repolens hook: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 0


def cmd_preflight(args: argparse.Namespace, s: Settings) -> int:
    from .agents.preflight import preflight

    s.entitlements().require("preflight")
    paths = list(args.paths)
    if args.staged or args.diff:
        from .diff import parse_diff

        if args.staged:
            diff = _git_out(args.repo, "diff", "--cached", "--no-color", "--no-ext-diff")
        else:
            diff = _read(args.diff)
        paths += [f.path for f in parse_diff(diff) if not f.is_deleted]
    if not paths:
        print("Name files, or use --staged or --diff.", file=sys.stderr)
        return 1
    out = preflight(_open_store(args), paths)
    if args.json:
        print(json.dumps(out, indent=2))
        return 0
    if args.markdown:
        from .agents.preflight import preflight_markdown

        print(preflight_markdown(out))
        return 2 if (args.fail_on == "review_first" and out["verdict"] == "review_first") else 0
    print(f"{out['verdict'].replace('_', ' ').upper()}: {out['summary']}")
    for f in out["files"]:
        if not f["known"]:
            print(f"  {f['path']}: no history")
            continue
        extra = f" · bug-fix chance {f['fix_probability_90d']:.0%} in 90 days (riskier than {f['riskier_than_pct_of_files']}% of files)" if "fix_probability_90d" in f else ""
        print(f"  {f['path']}: risk {f['risk']}, {plural(f['commits'], 'commit')}, bus factor {f['bus_factor']}{extra}")
        for w in f.get("why", []):
            print(f"      - {w}")
    for step in out["next_steps"]:
        print(f"  > {step}")
    return 2 if (args.fail_on == "review_first" and out["verdict"] == "review_first") else 0


def cmd_forecast(args: argparse.Namespace, s: Settings) -> int:
    from .risk_model import forecast

    s.entitlements().require("prediction")
    fc = forecast(_open_store(args))
    a = fc.assessment
    if not fc.usable:
        print("Not enough bug-fix history here to forecast reliably." + (f" ({a['reason']})" if a.get("reason") else ""))
        return 1
    print(f"Backtest on this repository: AUC {a['model']['auc']:.2f} against {a['baseline_recent_commits']['auc']:.2f} for 'count recent commits'; "
          f"the top 10% of files held {a['model']['lift']:.1f}x the average share of bug fixes.\n")
    for p, (prob, why) in sorted(fc.files.items(), key=lambda kv: -kv[1][0])[: args.limit]:
        print(f"{prob:5.0%}  {p}\n        " + "; ".join(d for d, _ in why))
    return 0


def cmd_leave(args: argparse.Namespace, s: Settings) -> int:
    s.entitlements().require("simulator")
    store = _open_store(args)
    people = {a["email"]: a for a in store.authors(10_000)}
    emails = []
    for who in args.who:
        hit = [e for e, a in people.items() if who.lower() in (e.lower(), a["name"].lower())] or \
              [e for e, a in people.items() if who.lower() in a["name"].lower() or who.lower() in e.lower()]
        if not hit:
            print(f"No contributor matches '{who}'.", file=sys.stderr)
            return 1
        emails.append(hit[0])
    d = store.departure(emails)
    names = ", ".join(p["name"] for p in d["people"])
    print(f"If {names} left: {d['orphaned']} of {d['files_total']} code files would have no active owner "
          f"({d['orphaned_share']:.0%} of files, {d['risk_share']:.0%} of the repository's risk); {d['fragile']} more would depend on one person.")
    for f in d["top_orphaned"][:8]:
        print(f"  {f['path']}  (risk {f['risk']}, they made {f['share']:.0%} of its commits)")
    for h in d["handover"]:
        print(f"  hand over to {h['name']}: {plural(h['count'], 'file')}, e.g. {', '.join(h['files'][:2])}")
    return 0


def cmd_llm_check(args: argparse.Namespace, s: Settings) -> int:
    """Send one small request so you can see which model RepoLens will use and whether it answers."""
    from .llm import resolve_llm

    spec = resolve_llm(s)
    if spec is None:
        print("No model configured: RepoLens will use its offline path.\n"
              "Set GEMINI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY or ANTHROPIC_API_KEY, or run Ollama and set\n"
              "REPOLENS_LLM_PROVIDER=ollama.", file=sys.stderr)
        return 1
    provider, _key, base, model = spec
    print(f"provider: {provider}\nmodel:    {model}" + (f"\nendpoint: {base}" if base else ""))
    llm = make_llm(s)
    text = llm.complete("Answer in one short sentence.", "What is a git commit?", max_tokens=80)
    if not text:
        why = getattr(llm, "last_error", "") or "no reason was reported"
        print(f"The model did not answer: {why}.", file=sys.stderr)
        return 1
    print(f"answer:   {text}")
    return 0


def cmd_eval(args: argparse.Namespace, s: Settings) -> int:
    from .evals import run_all

    return run_all(args.cases, args.min_score)


def _use_utf8() -> None:
    """Windows consoles default to a legacy code page; RepoLens prints and reads UTF-8 (names, arrows, hook JSON)."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError, OSError):
            stream.reconfigure(encoding="utf-8", errors="replace")      # type: ignore[union-attr]


def main(argv: list[str] | None = None) -> int:
    _use_utf8()
    p = argparse.ArgumentParser(prog="repolens", description="AI teammate for GitHub")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("review", help="review a diff or a GitHub PR")
    r.add_argument("--diff", default="-", help="diff file, or - for stdin")
    r.add_argument("--pr", help="owner/repo#123 (needs GITHUB_TOKEN)")
    r.add_argument("--repo", help="local checkout to build blast-radius index from")
    r.add_argument("--json", action="store_true")
    r.add_argument("--fail-on-critical", action="store_true")
    r.add_argument("--db", default=".repolens/history.db", help="use history from this database if it exists")
    r.set_defaults(fn=cmd_review)

    t = sub.add_parser("triage", help="triage an issue (JSON with title/body)")
    t.add_argument("issue", help="issue JSON file, or -")
    t.add_argument("--existing", help="JSON list of open issues for duplicate detection")
    t.add_argument("--repo")
    t.set_defaults(fn=cmd_triage)

    lc = sub.add_parser("llm-check", help="test the configured model with one small request")
    lc.set_defaults(fn=cmd_llm_check)

    a = sub.add_parser("ask", help="ask a question about a local repository")
    a.add_argument("question")
    a.add_argument("--repo", default=".")
    a.set_defaults(fn=cmd_ask)

    def add_db(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--db", default=".repolens/history.db", help="history database (default: %(default)s)")

    pf = sub.add_parser("preflight", help="what to know before editing these files")
    pf.add_argument("paths", nargs="*")
    pf.add_argument("--staged", action="store_true", help="check the files in `git diff --cached`")
    pf.add_argument("--diff", help="check the files in this diff file, or - for stdin")
    pf.add_argument("--repo", default=".", help="repository for --staged")
    pf.add_argument("--markdown", action="store_true", help="print a comment-ready block")
    pf.add_argument("--json", action="store_true")
    pf.add_argument("--fail-on", choices=["never", "review_first"], default="never", help="exit 2 when the verdict is review_first")
    add_db(pf)
    pf.set_defaults(fn=cmd_preflight)

    cm = sub.add_parser("comment", help="post a review as the RepoLens comment on a pull request")
    cm.add_argument("--repo", required=True, help="owner/name")
    cm.add_argument("--pr", type=int, required=True)
    cm.add_argument("--file", default="-", help="markdown file, or - for stdin")
    cm.set_defaults(fn=cmd_comment)

    ini = sub.add_parser("init", help="set RepoLens up in a repository: history, Claude Code hook, optional pre-commit and PR workflow")
    ini.add_argument("repo", nargs="?", default=".")
    ini.add_argument("--ask-on", choices=["never", "review_first"], default="never", help="make Claude Code ask before editing files that need a review first")
    ini.add_argument("--pre-commit", action="store_true", help="also add a git pre-commit hook")
    ini.add_argument("--action", default="", metavar="OWNER/REPO@VERSION", help="also add the pull request workflow, using the RepoLens action hosted there")
    ini.add_argument("--no-ingest", action="store_true", help="do not read the history now")
    ini.add_argument("--max-commits", type=int, default=3000)
    ini.add_argument("--dry-run", action="store_true", help="show what would be done without changing anything")
    ini.set_defaults(fn=cmd_init)

    hk = sub.add_parser("hook", help="Claude Code PreToolUse hook: warn the agent before it edits a risky file")
    hk.add_argument("--db", default=".repolens/history.db", help="history database, relative to the repository root")
    hk.add_argument("--ask-on", choices=["never", "review_first"], default="never", help="ask the person before editing files that need a review first")
    hk.set_defaults(fn=cmd_hook)

    fo = sub.add_parser("forecast", help="files most likely to need a bug fix soon, with a backtest")
    fo.add_argument("--limit", type=int, default=10)
    add_db(fo)
    fo.set_defaults(fn=cmd_forecast)

    lv = sub.add_parser("leave", help="what happens to the code if someone leaves")
    lv.add_argument("who", nargs="+", help="name or email (one to five people)")
    add_db(lv)
    lv.set_defaults(fn=cmd_leave)

    ing = sub.add_parser("ingest", help="mine a git repository's history into the database")
    ing.add_argument("repo", nargs="?", default=".")
    ing.add_argument("--max-commits", type=int, default=3000)
    ing.add_argument("--rev", default="HEAD", help="read history up to this branch, tag or commit (CI uses the PR's base)")
    ing.add_argument("--max-files-per-commit", type=int, default=20, help="skip mass-edit commits above this size")
    add_db(ing)
    ing.set_defaults(fn=cmd_ingest)

    hs = sub.add_parser("hotspots", help="riskiest files")
    hs.add_argument("--limit", type=int, default=15)
    hs.add_argument("--module")
    hs.add_argument("--all-files", action="store_true", help="include config and docs (default: source and tests)")
    hs.add_argument("--json", action="store_true")
    add_db(hs)
    hs.set_defaults(fn=cmd_hotspots)

    dp = sub.add_parser("deps", help="what a file imports and which files import it")
    dp.add_argument("path")
    dp.add_argument("--json", action="store_true")
    add_db(dp)
    dp.set_defaults(fn=cmd_deps)

    bl = sub.add_parser("blast-radius", help="what tends to change when a file changes")
    bl.add_argument("path")
    bl.add_argument("--depth", type=int, default=2)
    bl.add_argument("--json", action="store_true")
    add_db(bl)
    bl.set_defaults(fn=cmd_blast)

    ow = sub.add_parser("owners", help="who has worked on a file")
    ow.add_argument("path")
    add_db(ow)
    ow.set_defaults(fn=cmd_owners)

    ex = sub.add_parser("explain", help="plain-language risk explanation for a file")
    ex.add_argument("path")
    add_db(ex)
    ex.set_defaults(fn=cmd_explain)

    mc = sub.add_parser("mcp", help="serve history tools to AI agents over MCP (stdio)")
    mc.add_argument("--repo", help="also enable code search for this repository")
    add_db(mc)
    mc.set_defaults(fn=cmd_mcp)

    sv = sub.add_parser("serve", help="run the dashboard and webhook server")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8080)
    sv.add_argument("--repo", help="optional: add this local repository to the workspace at startup")
    sv.add_argument("--home", help="where repositories and mined history are kept (default: ~/.repolens)")
    sv.add_argument("--max-commits", type=int, default=3000)
    sv.add_argument("--insecure-no-auth", action="store_true", help="allow a non-loopback bind without REPOLENS_AUTH_TOKEN")
    sv.add_argument("--reingest", action="store_true", help="rebuild history even if the database exists")
    sv.set_defaults(fn=cmd_serve)

    e = sub.add_parser("eval", help="run the evaluation suite")
    e.add_argument("--cases", default="evals")
    e.add_argument("--min-score", type=float, default=0.85)
    e.set_defaults(fn=cmd_eval)

    args = p.parse_args(argv)
    try:
        return args.fn(args, Settings())
    except RepoError as e:
        print(f"repolens: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
