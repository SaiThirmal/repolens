"""Which files are likely to need a bug fix soon?  A model trained on each repository's own history.

The question is narrow on purpose: *will this file be touched by a bug-fix commit in the next
``HORIZON_DAYS`` days?*  The answer comes from a small logistic regression over features that
can all be read off git (recent churn, past fixes, how many people know the file, ...).

Two rules keep the numbers honest:

* **No peeking.**  Every training row is a snapshot: features use only commits before the cutoff,
  the label uses only commits after it.  The backtest trains on early snapshots and is scored on
  later ones, with a gap so label windows cannot overlap.
* **A baseline to beat.**  The backtest reports the same metrics for "just count recent commits".
  If the model does not beat that on a repository, :func:`assess` says so instead of dressing
  guesses up as predictions.

Pure Python on purpose: no numpy, no training service, nothing to install.
"""
from __future__ import annotations

import json
import math
import re
from bisect import bisect_left
from importlib import resources
from dataclasses import dataclass, field

DAY = 86400
HORIZON_DAYS = 90
STEP_DAYS = 30
MIN_POSITIVES = 15        # fewer labelled bug-fix touches than this and the evaluation means nothing
MIN_TEST_ROWS = 150

# A commit subject that reads as a bug fix.  Deliberately conservative: a missed fix only makes a
# label noisier, a false one teaches the model something untrue.
_FIX = re.compile(
    r"\b(fix(?:es|ed|ing)?|bug(?:fix(?:es)?)?|hotfix|regress(?:ion|ed)?|crash(?:es|ed)?|revert(?:s|ed)?|"
    r"broken|incorrect(?:ly)?|wrong|leak(?:s|ing)?|race condition|deadlock|off[- ]by[- ]one|"
    r"fail(?:s|ed|ure)? (?:to|when|on|with)|doesn'?t work|does not work|not working)\b", re.I)
_NOT_FIX = re.compile(r"^(?:docs?|chore|style|ci|build|test|tests|typo|release|bump|merge)\b|\b(?:typos?|docs?|documentation|readme|changelog|lint|flake8|mypy)\b", re.I)


def is_fix(subject: str) -> bool:
    """True when a commit subject reads like a bug fix rather than a feature, docs or chore."""
    s = subject.strip()
    return bool(_FIX.search(s)) and not _NOT_FIX.search(s)


FEATURES = [
    ("commits_30d", "commits in the last 30 days"),
    ("commits_90d", "commits in the last 90 days"),
    ("commits_365d", "commits in the last year"),
    ("commits_all", "commits overall"),
    ("fixes_180d", "bug fixes in the last 180 days"),
    ("fixes_all", "bug fixes overall"),
    ("fix_share", "share of its commits that were bug fixes"),
    ("churn_90d", "lines changed in the last 90 days"),
    ("authors_all", "people who have changed it"),
    ("authors_90d", "people who changed it in the last 90 days"),
    ("top_share", "share of commits by its main author"),
    ("age", "age"),
    ("idle", "days since it last changed"),
    ("spread", "files changed alongside it per commit"),
    ("size", "size"),
    ("since_fix", "days since its last bug fix"),
    ("per_commit", "lines changed per commit"),
]


@dataclass
class Event:
    ts: int
    add: int
    dele: int
    author: str
    nfiles: int
    fix: bool


def _log(x: float) -> float:
    return math.log1p(max(0.0, x))


def features_at(events: list[Event], cutoff: int) -> list[float] | None:
    """Feature vector for one file as of ``cutoff``, from earlier events only. None if it did not exist yet."""
    n = bisect_left([e.ts for e in events], cutoff)   # events are sorted; strictly before the cutoff
    past = events[:n]
    if not past:
        return None
    c30 = c90 = c365 = f180 = churn90 = 0
    fixes = 0
    authors: dict[str, int] = {}
    recent: set[str] = set()
    spread = added = removed = 0
    last_fix: int | None = None
    for e in past:
        age = cutoff - e.ts
        if age <= 30 * DAY:
            c30 += 1
        if age <= 90 * DAY:
            c90 += 1
            churn90 += e.add + e.dele
            recent.add(e.author)
        if age <= 365 * DAY:
            c365 += 1
        if e.fix:
            fixes += 1
            if age <= 180 * DAY:
                f180 += 1
        authors[e.author] = authors.get(e.author, 0) + 1
        spread += e.nfiles
        added += e.add
        removed += e.dele
        if e.fix:
            last_fix = e.ts
    total = len(past)
    return [_log(c30), _log(c90), _log(c365), _log(total), _log(f180), _log(fixes), fixes / total, _log(churn90),
            _log(len(authors)), _log(len(recent)), max(authors.values()) / total,
            _log((cutoff - past[0].ts) / DAY), _log((cutoff - past[-1].ts) / DAY), _log(spread / total),
            _log(added - removed), _log(min(2000.0, (cutoff - last_fix) / DAY) if last_fix is not None else 2000.0),
            _log((added + removed) / total)]


# --------------------------------------------------------------------------- data

@dataclass
class History:
    events: dict[str, list[Event]]
    first_ts: int
    last_ts: int

    @property
    def paths(self) -> list[str]:
        return sorted(self.events)


def load_history(store) -> History:
    """Per-file event lists from a HistoryStore: source files that still exist, without bot commits."""
    rows = store._all(
        "SELECT c.hash, c.ts, c.subject, c.author, c.nfiles, ch.path, ch.add_, ch.del_ FROM commits c "
        "JOIN changes ch ON ch.hash = c.hash JOIN file_stats f ON f.path = ch.path "
        "LEFT JOIN authors a ON a.email = c.author "
        "WHERE c.skipped = 0 AND COALESCE(a.bot, 0) = 0 AND f.exist = 1 AND f.kind = 'source' ORDER BY c.ts, c.hash")
    events: dict[str, list[Event]] = {}
    fixes: dict[str, bool] = {}
    for r in rows:
        if r["hash"] not in fixes:
            fixes[r["hash"]] = is_fix(r["subject"] or "")
        events.setdefault(r["path"], []).append(
            Event(r["ts"], r["add_"], r["del_"], r["author"], r["nfiles"], fixes[r["hash"]]))
    lo = store._one("SELECT MIN(ts) AS a, MAX(ts) AS b FROM commits WHERE skipped = 0") or {}
    return History(events, lo.get("a") or 0, lo.get("b") or 0)


@dataclass
class Row:
    path: str
    cutoff: int
    x: list[float]
    y: int
    raw: dict[str, float] = field(default_factory=dict)


def snapshots(h: History, horizon: int = HORIZON_DAYS, step: int = STEP_DAYS, warmup: int = 120) -> list[Row]:
    """One row per (file, month): features before the cutoff, label = a bug fix touches it in the next ``horizon`` days."""
    rows: list[Row] = []
    start = h.first_ts + warmup * DAY
    end = h.last_ts - horizon * DAY
    cutoff = start
    while cutoff <= end:
        for path, ev in h.events.items():
            x = features_at(ev, cutoff)
            if x is None:
                continue
            hi = cutoff + horizon * DAY
            y = int(any(e.fix and cutoff <= e.ts < hi for e in ev))
            rows.append(Row(path, cutoff, x, y))
        cutoff += step * DAY
    return rows


# --------------------------------------------------------------------------- model

@dataclass
class Model:
    mean: list[float]
    std: list[float]
    weights: list[float]
    bias: float
    trained_on: int = 0

    def to_dict(self) -> dict:
        return {"features": [n for n, _ in FEATURES], "mean": self.mean, "std": self.std, "weights": self.weights,
                "bias": self.bias, "trained_on": self.trained_on}

    @classmethod
    def from_dict(cls, d: dict) -> Model:
        if d.get("features") != [n for n, _ in FEATURES]:
            raise ValueError("pretrained weights do not match the current feature list; retrain with scripts/train_prior.py")
        return cls(d["mean"], d["std"], d["weights"], d["bias"], d.get("trained_on", 0))

    def z(self, x: list[float]) -> list[float]:
        return [(v - m) / s for v, m, s in zip(x, self.mean, self.std, strict=True)]

    def score(self, x: list[float]) -> float:
        t = self.bias + sum(w * v for w, v in zip(self.weights, self.z(x), strict=True))
        return 1 / (1 + math.exp(-max(-30.0, min(30.0, t))))

    def reasons(self, x: list[float], limit: int = 3) -> list[tuple[str, float]]:
        """The facts pushing this file's probability up the most, as (plain sentence, contribution)."""
        contrib = sorted(((w * v, i, v) for i, (w, v) in enumerate(zip(self.weights, self.z(x), strict=True))), reverse=True)
        out = []
        for c, i, z in contrib[:limit]:
            if c <= 0.15:
                break
            hi, lo, frac = _PHRASES[FEATURES[i][0]]
            raw = x[i] if frac else math.expm1(x[i])
            if FEATURES[i][0] == "idle" and z <= 0 and round(raw) <= 1:
                out.append(("it changed in the most recent commits", c))
                continue
            out.append((say(hi if z > 0 else lo, round(raw), round(100 * raw)), c))
        return out


def say(template: str, v: int, p: int = 0) -> str:
    """Fill a reason template so a count of one is grammatical: "1 commit", "1 day", "1 person has"."""
    one = v == 1
    return template.format(v=v, p=p, s="" if one else "s", fixes="fix" if one else "fixes",
                           people="person" if one else "people", have="has" if one else "have")


# name -> (phrase when the value is high, phrase when it is low, value is a 0..1 share)
_PHRASES: dict[str, tuple[str, str, bool]] = {
    "commits_30d": ("{v} commit{s} in the last 30 days", "no commits in the last 30 days", False),
    "commits_90d": ("{v} commit{s} in the last 90 days", "quiet for the last 90 days", False),
    "commits_365d": ("{v} commit{s} in the last year", "few commits in the last year", False),
    "commits_all": ("{v} commit{s} overall", "few commits overall", False),
    "fixes_180d": ("{v} bug {fixes} in the last 180 days", "no bug fixes in the last 180 days", False),
    "fixes_all": ("{v} bug {fixes} overall", "few bug fixes overall", False),
    "fix_share": ("{p}% of its commits were bug fixes", "few of its commits were bug fixes", True),
    "churn_90d": ("{v} line{s} changed in the last 90 days", "little change in the last 90 days", False),
    "authors_all": ("{v} different {people} {have} changed it", "only a few people have changed it", False),
    "authors_90d": ("{v} {people} changed it in the last 90 days", "few people changed it recently", False),
    "top_share": ("one person made {p}% of its commits", "its commits are spread across several people", True),
    "age": ("it has existed for {v} day{s}", "it is a young file", False),
    "idle": ("it has not changed for {v} day{s}", "it last changed {v} day{s} ago", False),
    "spread": ("it changes alongside {v} other file{s} per commit", "it mostly changes on its own", False),
    "size": ("it is about {v} line{s} long", "it is a small file", False),
    "since_fix": ("its last bug fix was {v} day{s} ago", "it has had no recent bug fix", False),
    "per_commit": ("its commits change {v} line{s} on average", "its commits are small", False),
}


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting for the small normal-equation systems below."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[piv] = m[piv], m[col]
        if abs(m[col][col]) < 1e-12:
            m[col][col] = 1e-12
        for r in range(col + 1, n):
            f = m[r][col] / m[col][col]
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (m[i][n] - sum(m[i][j] * x[j] for j in range(i + 1, n))) / m[i][i]
    return x


def fit(rows: list[Row], l2: float = 5.0, iterations: int = 12, prior: Model | None = None) -> Model:
    """Logistic regression by Newton's method (iteratively reweighted least squares), with L2 shrinkage.

    With a ``prior`` the weights are shrunk toward the prior's instead of toward zero: a repository with
    little history leans on what is true across many repositories, and one with a lot of history can
    move away from it.
    """
    d = len(rows[0].x)
    n = len(rows)
    if prior is not None:
        mean, std = prior.mean, prior.std
    else:
        mean = [sum(r.x[j] for r in rows) / n for j in range(d)]
        std = [max(1e-6, math.sqrt(sum((r.x[j] - mean[j]) ** 2 for r in rows) / n)) for j in range(d)]
    zs = [[(r.x[j] - mean[j]) / std[j] for j in range(d)] + [1.0] for r in rows]   # last column = bias
    ys = [r.y for r in rows]
    w0 = (prior.weights + [prior.bias]) if prior is not None else [0.0] * (d + 1)
    w = w0[:]
    for _ in range(iterations):
        grad = [0.0] * (d + 1)
        hess = [[0.0] * (d + 1) for _ in range(d + 1)]
        for z, y in zip(zs, ys, strict=True):
            t = sum(wi * zi for wi, zi in zip(w, z, strict=True))
            p = 1 / (1 + math.exp(-max(-30.0, min(30.0, t))))
            s = p * (1 - p) + 1e-9
            e = p - y
            for i in range(d + 1):
                zi = z[i]
                grad[i] += e * zi
                hi = hess[i]
                sz = s * zi
                for j in range(i, d + 1):
                    hi[j] += sz * z[j]
        for i in range(d):               # shrink the weights toward the prior (or zero)
            grad[i] += l2 * (w[i] - w0[i])
            hess[i][i] += l2
        grad[d] += 0.5 * (w[d] - w0[d])  # and the bias, lightly: with one class only it would run away
        hess[d][d] += 0.5
        for i in range(d + 1):
            for j in range(i):
                hess[i][j] = hess[j][i]
        step = [max(-2.0, min(2.0, v)) for v in _solve(hess, grad)]   # damped: never leap across the sigmoid
        w = [wi - si for wi, si in zip(w, step, strict=True)]
        if max(abs(si) for si in step) < 1e-5:
            break
    return Model(mean, std, w[:d], w[d], n)


# --------------------------------------------------------------------------- evaluation

def auc(scores: list[float], labels: list[int]) -> float | None:
    """Probability a random file that got a fix outranks one that did not (0.5 = coin flip). Ties count half."""
    pos = sum(labels)
    neg = len(labels) - pos
    if not pos or not neg:
        return None
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    rank_sum = 0.0
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        rank_sum += avg * sum(labels[order[k]] for k in range(i, j + 1))
        i = j + 1
    return (rank_sum - pos * (pos + 1) / 2) / (pos * neg)


def _top_precision(scores: list[float], labels: list[int], frac: float = 0.1) -> float:
    k = max(1, int(len(scores) * frac))
    # ties are broken against the scorer (worst case) so a flat score cannot look good
    order = sorted(range(len(scores)), key=lambda i: (-scores[i], -labels[i]))
    top = order[:k]
    # worst-case tie handling: replace tied-label advantage by expected value
    cut = scores[order[k - 1]]
    tied = [i for i in range(len(scores)) if scores[i] == cut]
    if len(tied) > k:
        sure = [i for i in range(len(scores)) if scores[i] > cut]
        rate = sum(labels[i] for i in tied) / len(tied)
        return (sum(labels[i] for i in sure) + rate * (k - len(sure))) / k
    return sum(labels[i] for i in top) / k


def _metrics(scores: list[float], labels: list[int]) -> dict:
    base = sum(labels) / len(labels)
    top = _top_precision(scores, labels)
    return {"auc": auc(scores, labels), "top10_hit_rate": top, "lift": (top / base) if base else None}


PRIOR_L2 = 80.0        # how strongly a repository is held to the cross-repository model
MIN_OWN_ROWS = 300     # below this a repository's own rows are too few to adjust anything


def load_prior() -> tuple[Model, dict] | None:
    """The pretrained cross-repository model shipped with RepoLens, plus the notes about how it was trained."""
    try:
        raw = json.loads(resources.files("repolens").joinpath("data/risk_prior.json").read_text(encoding="utf-8"))
        return Model.from_dict(raw["model"]), raw.get("meta", {})
    except (OSError, ValueError, KeyError):
        return None


def _adapt(rows: list[Row], prior: Model | None, l2: float) -> Model | None:
    """The prior alone for thin histories, the prior nudged by the repository's own rows otherwise."""
    if len({r.y for r in rows}) < 2:             # all fixed or none fixed: nothing to learn the contrast from
        return prior
    if prior is not None and len(rows) < MIN_OWN_ROWS:
        return prior
    if prior is None and len(rows) < 200:
        return None
    return fit(rows, PRIOR_L2, prior=prior) if prior is not None else fit(rows, l2)


def backtest(h: History, horizon: int = HORIZON_DAYS, l2: float = 5.0, prior: Model | None = None) -> dict:
    """Train on the early part of the history, score on the later part, compare with a naive baseline."""
    rows = snapshots(h, horizon)
    if not rows:
        return {"ok": False, "reason": "not enough history"}
    cuts = sorted({r.cutoff for r in rows})
    split = cuts[int(len(cuts) * 0.6)]
    train = [r for r in rows if r.cutoff + horizon * DAY <= split]       # labels fully known before the split
    test = [r for r in rows if r.cutoff >= split]
    pos = sum(r.y for r in test)
    if len(train) < 200 or len(test) < MIN_TEST_ROWS or pos < MIN_POSITIVES or pos == len(test):
        return {"ok": False, "reason": "not enough bug-fix history to test predictions",
                "test_rows": len(test), "test_fixes": pos}
    model = _adapt(train, prior, l2)
    if model is None:
        return {"ok": False, "reason": "not enough history to train", "test_rows": len(test), "test_fixes": pos}
    labels = [r.y for r in test]
    probs = [model.score(r.x) for r in test]
    ranked = sorted(range(len(test)), key=lambda i: -probs[i])[:max(1, len(test) // 10)]
    idx = {name: i for i, (name, _) in enumerate(FEATURES)}
    return {
        "ok": True, "horizon_days": horizon, "train_rows": len(train), "test_rows": len(test),
        "test_fixes": pos, "base_rate": pos / len(test),
        "model": _metrics(probs, labels),
        "calibration": {"predicted": sum(probs) / len(probs), "actual": pos / len(test),
                        "top10_predicted": sum(probs[i] for i in ranked) / len(ranked),
                        "top10_actual": sum(labels[i] for i in ranked) / len(ranked)},
        "baseline_recent_commits": _metrics([r.x[idx["commits_90d"]] for r in test], labels),
        "baseline_past_fixes": _metrics([r.x[idx["fixes_all"]] for r in test], labels),
    }


def assess(h: History, prior: Model | None = None) -> dict:
    """Backtest plus a verdict the UI can show: is the model good enough on this repository to be worth reading?"""
    bt = backtest(h, prior=prior)
    if not bt["ok"]:
        return {**bt, "usable": False}
    m, b = bt["model"], bt["baseline_recent_commits"]
    usable = (m["auc"] or 0) >= 0.62 and (m["auc"] or 0) > (b["auc"] or 0) + 0.01
    return {**bt, "usable": usable}


def predict_current(h: History, prior: Model | None = None) -> dict[str, tuple[float, list[tuple[str, float]]]]:
    """Probability each file needs a bug fix in the next ``HORIZON_DAYS`` days, with the reasons behind it."""
    rows = [r for r in snapshots(h) if r.cutoff + HORIZON_DAYS * DAY <= h.last_ts]
    model = _adapt(rows, prior, 5.0) if any(r.y for r in rows) or prior is not None else None
    if model is None:
        return {}
    now = h.last_ts + 1
    out = {}
    for path, ev in h.events.items():
        x = features_at(ev, now)
        if x is not None:
            out[path] = (model.score(x), model.reasons(x))
    return out


@dataclass
class Forecast:
    """What the model says about a repository, ready to serve: the evaluation and a probability per file."""
    assessment: dict
    files: dict[str, tuple[float, list[tuple[str, float]]]]
    pretrained: dict | None = None      # notes on the shipped model, when one was used

    @property
    def usable(self) -> bool:
        return bool(self.assessment.get("usable")) and bool(self.files)

    def rank(self, path: str) -> float | None:
        """Share of files this one is riskier than (0..1), so a probability can be read as 'top 5%'."""
        if path not in self.files:
            return None
        p = self.files[path][0]
        return sum(1 for q, _ in self.files.values() if q < p) / len(self.files)


def forecast(store) -> Forecast:
    """Compute (and cache per store) the forecast. The cache key changes whenever history is re-mined."""
    key = (store.ref_ts, store._count("SELECT COUNT(*) FROM commits"))
    hit = getattr(store, "_forecast_cache", None)
    if hit and hit[0] == key:
        return hit[1]
    h = load_history(store)
    loaded = load_prior()
    prior, meta = (loaded if loaded else (None, None))
    result = Forecast(assess(h, prior), predict_current(h, prior), meta)
    store._forecast_cache = (key, result)
    return result
