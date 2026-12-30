"""Production guards for the HTTP server: authentication, host allow-list, rate limits, access logs.

Everything here is pure standard library plus Starlette, and each piece is small enough to read in one go.
"""
from __future__ import annotations

import base64
import hmac
import json
import logging
import re
import secrets
import time
from collections import OrderedDict, deque

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .config import Settings

log = logging.getLogger("repolens.http")

# Reachable without credentials: orchestrator probes, and the webhook (it verifies its own HMAC).
PUBLIC_PATHS = {"/healthz", "/readyz", "/webhook"}
# Endpoints that cost real money or CPU per call.
LIMITED_PATHS = re.compile(r"^(/api/(ask|review|repos)|/api/r/[^/]+/(ask|review)|/api/repos/[^/]+/refresh|/webhook)$")
LOOPBACK_HOSTS = ["localhost", "127.0.0.1", "[::1]", "::1"]


def is_loopback(host: str) -> bool:
    return host in {"127.0.0.1", "localhost", "::1", "[::1]"}


_NAMED = re.compile(r"^([A-Za-z][\w.-]{0,39})=(.+)$")


def parse_tokens(raw: str) -> list[tuple[str, str]]:
    """``REPOLENS_AUTH_TOKEN`` holds one token, or several separated by commas. Write ``name=token`` to name one,
    so access can be revoked per person and the access log says who made a request. A bare token is called ``shared``."""
    out: list[tuple[str, str]] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        m = _NAMED.match(part)
        out.append((m.group(1), m.group(2)) if m else ("shared", part))
    return out


def identify(raw_tokens: str, header: str | None) -> str | None:
    """The name of the person whose token the request carries, or None. Accepts ``Bearer <token>`` or HTTP Basic with
    the token as the password. Every token is compared, so the time taken does not reveal which one matched."""
    tokens = parse_tokens(raw_tokens)
    if not tokens or not header:
        return None
    scheme, _, value = header.partition(" ")
    supplied = ""
    if scheme.lower() == "bearer":
        supplied = value.strip()
    elif scheme.lower() == "basic":
        try:
            supplied = base64.b64decode(value.strip(), validate=True).decode("utf-8").partition(":")[2]
        except (ValueError, UnicodeDecodeError):
            return None
    who = None
    for name, token in tokens:
        if hmac.compare_digest(supplied.encode(), token.encode()) and who is None:
            who = name
    return who


def token_ok(expected: str, header: str | None) -> bool:
    return identify(expected, header) is not None


class RateLimiter:
    """Sliding-window limiter, per client key, bounded in memory."""

    def __init__(self, per_minute: int, max_keys: int = 10_000) -> None:
        self.per_minute, self.max_keys = per_minute, max_keys
        self.hits: OrderedDict[str, deque[float]] = OrderedDict()

    def check(self, key: str, now: float | None = None) -> float:
        """Return 0 if allowed, otherwise the seconds to wait."""
        if self.per_minute <= 0:
            return 0.0
        now = time.monotonic() if now is None else now
        q = self.hits.pop(key, None) or deque()
        while q and now - q[0] >= 60:
            q.popleft()
        wait = 0.0
        if len(q) >= self.per_minute:
            wait = 60 - (now - q[0])
        else:
            q.append(now)
        self.hits[key] = q
        while len(self.hits) > self.max_keys:
            self.hits.popitem(last=False)
        return wait


def client_ip(request: Request, trust_proxy: bool) -> str:
    if trust_proxy:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()[:64]
    return request.client.host if request.client else "unknown"


def install(app: FastAPI, settings: Settings) -> None:
    limiter = RateLimiter(settings.rate_limit)
    allowed = {h.lower() for h in settings.allowed_hosts}

    @app.middleware("http")
    async def guard(request: Request, call_next):
        started = time.perf_counter()
        rid = request.headers.get("x-request-id", "")[:64] or secrets.token_hex(6)
        path, method = request.url.path, request.method
        resp: Response
        user: str | None = ""
        host = request.headers.get("host", "").lower()
        host_name = host if host.startswith("[") and host.endswith("]") else host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        if allowed and host_name not in allowed and "*" not in allowed:
            resp = JSONResponse({"detail": "invalid host"}, status_code=400)
        elif settings.auth_token and path not in PUBLIC_PATHS and not (user := identify(settings.auth_token, request.headers.get("authorization"))):
            resp = JSONResponse({"detail": "authentication required"}, status_code=401,
                                headers={"WWW-Authenticate": 'Basic realm="RepoLens", charset="UTF-8"'})
        else:
            wait = limiter.check(f"expensive|{client_ip(request, settings.trust_proxy)}") if method == "POST" and LIMITED_PATHS.match(path) else 0.0
            if wait:
                resp = JSONResponse({"detail": "rate limit exceeded"}, status_code=429, headers={"Retry-After": str(int(wait) + 1)})
            else:
                try:
                    resp = await call_next(request)
                except Exception:
                    log.exception("unhandled error rid=%s %s %s", rid, method, path)
                    resp = JSONResponse({"detail": "internal error", "request_id": rid}, status_code=500)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Cache-Control", "no-store" if path.startswith("/api") else "no-cache")
        resp.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        resp.headers["X-Request-ID"] = rid
        ms = round((time.perf_counter() - started) * 1000, 1)
        log.info("%s %s -> %s in %sms", method, path, resp.status_code, ms,
                 extra={"rid": rid, "method": method, "path": path, "status": resp.status_code, "ms": ms,
                        "client": client_ip(request, settings.trust_proxy), "user": user or ""})
        return resp


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + "Z",
               "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        for k in ("rid", "method", "path", "status", "ms", "client", "user"):
            if hasattr(record, k) and getattr(record, k) != "":
                out[k] = getattr(record, k)
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out)


def configure_logging(settings: Settings) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter() if settings.log_json else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(getattr(logging, settings.log_level, logging.INFO))
