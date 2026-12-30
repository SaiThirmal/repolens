"""Fast, deterministic checks that run on every added line of a PR.

These are the high-precision "never ship this" patterns. The LLM is used for
judgement calls; rules are used for things we can be certain about, so the
bot's most important warnings never depend on model behaviour.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .diff import FileDiff

SEVERITY_ORDER = {"critical": 3, "high": 2, "medium": 1, "low": 0}


@dataclass(frozen=True)
class Rule:
    id: str
    severity: str
    pattern: re.Pattern[str]
    message: str
    suggestion: str
    extensions: tuple[str, ...] | None = None  # None = all files


@dataclass
class Finding:
    rule: str
    severity: str
    path: str
    line: int
    message: str
    suggestion: str
    snippet: str


def _r(id: str, sev: str, pat: str, msg: str, fix: str, ext: tuple[str, ...] | None = None, flags: int = 0) -> Rule:
    return Rule(id, sev, re.compile(pat, flags), msg, fix, ext)


PY = (".py",)
JS = (".js", ".jsx", ".ts", ".tsx")

MAX_SCANNED_LINE = 2000

RULES: list[Rule] = [
    _r("hardcoded-secret", "critical",
       r"""(?i)(?:api[_-]?key|secret|token|passwd|password|private[_-]?key)[A-Za-z0-9_]{0,40}["']?\s*[:=]\s*["'][A-Za-z0-9_\-/+=]{12,}["']""",
       "Looks like a hardcoded credential.",
       "Load it from an environment variable or a secret manager, and rotate the leaked value."),
    _r("aws-access-key", "critical", r"\bAKIA[0-9A-Z]{16}\b",
       "AWS access key ID committed to the repository.",
       "Revoke the key in IAM immediately and read credentials from the environment or an IAM role."),
    _r("stripe-live-key", "critical", r"\b[sr]k_live_[A-Za-z0-9]{16,}\b",
       "Live Stripe key committed to the repository.",
       "Roll the key in the Stripe dashboard and load it from the environment."),
    _r("private-key-block", "critical", r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
       "Private key material in source control.",
       "Remove it from history, rotate the key, and mount it as a secret at runtime."),
    _r("github-token", "critical", r"\b(?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{30,}\b",
       "GitHub token committed to the repository.",
       "Revoke it at github.com/settings/tokens and use GITHUB_TOKEN or a secret instead."),
    _r("py-eval-exec", "high", r"\b(?:eval|exec)\s*\(",
       "eval/exec on dynamic input allows arbitrary code execution.",
       "Use ast.literal_eval, a parser, or an explicit dispatch table.", PY),
    _r("py-shell-true", "high", r"subprocess\.\w+\([^)]*shell\s*=\s*True",
       "subprocess with shell=True is vulnerable to command injection.",
       "Pass an argument list and drop shell=True.", PY),
    _r("py-os-system", "high", r"\bos\.system\s*\(",
       "os.system runs through a shell and is injection-prone.",
       "Use subprocess.run([...], check=True) with an argument list.", PY),
    _r("py-pickle-load", "high", r"\bpickle\.loads?\s*\(",
       "Unpickling untrusted data can execute arbitrary code.",
       "Use JSON or another data-only format for anything crossing a trust boundary.", PY),
    _r("py-yaml-load", "medium", r"\byaml\.load\s*\((?![^)]*Loader\s*=\s*(?:yaml\.)?SafeLoader)",
       "yaml.load without SafeLoader can construct arbitrary objects.",
       "Use yaml.safe_load.", PY),
    _r("py-verify-false", "high", r"verify\s*=\s*False",
       "TLS certificate verification is disabled.",
       "Remove verify=False; pin a CA bundle if you use a private CA.", PY),
    _r("py-bare-except", "low", r"^\s*except\s*:\s*(?:#.*)?$",
       "Bare except hides real failures and swallows KeyboardInterrupt.",
       "Catch the specific exception you expect.", PY),
    _r("sql-string-format", "high",
       r"""(?i)\b(?:execute|executemany|query|raw)\s*\(\s*(?:f["']|["'][^"']*["']\s*(?:%|\+|\.format))[^)]*\b(?:select|insert|update|delete)\b|(?i:\b(?:select|insert|update|delete)\b[^"'\n]*\{[^}]+\})""",
       "SQL built with string interpolation is open to SQL injection.",
       "Use parameterised queries: cursor.execute(sql, params)."),
    _r("js-eval", "high", r"(?<![\w.])eval\s*\(|new\s+Function\s*\(",
       "eval / new Function executes arbitrary strings as code.",
       "Use JSON.parse or a safe expression evaluator.", JS),
    _r("js-inner-html", "medium", r"\.innerHTML\s*=|dangerouslySetInnerHTML",
       "Assigning HTML from dynamic data risks XSS.",
       "Use textContent, or sanitise with DOMPurify before injecting HTML.", JS),
    _r("tls-reject-unauthorized", "high", r"rejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['\"]?0",
       "TLS verification is disabled.", "Remove it and trust the proper CA instead.", JS),
    _r("debug-leftover", "low", r"\b(?:breakpoint\(\)|pdb\.set_trace\(\)|debugger;|console\.log\()",
       "Debugging statement left in code.", "Remove it or switch to the project's logger."),
    _r("todo-fixme", "low", r"\b(?:TODO|FIXME|XXX)\b",
       "Unresolved TODO/FIXME introduced.", "Resolve it or link a tracking issue in the comment."),
    _r("weak-hash", "medium", r"\b(?:md5|sha1)\s*\(|hashlib\.(?:md5|sha1)\b",
       "MD5/SHA-1 are broken for security purposes.",
       "Use SHA-256+ (or argon2/bcrypt for passwords).", PY + JS),
    _r("permissive-cors", "medium", r"""(?i)(?:allow_origins\s*=\s*\[\s*["']\*["']|Access-Control-Allow-Origin["']?\s*[:,]\s*["']\*)""",
       "CORS allows every origin.", "List the exact origins that need access."),
]


def scan_diff(files: list[FileDiff]) -> list[Finding]:
    findings: list[Finding] = []
    for f in files:
        if f.is_deleted:
            continue
        for added in f.added:
            if len(added.text) > MAX_SCANNED_LINE:
                added = type(added)(added.number, added.text[:MAX_SCANNED_LINE])   # minified bundles, data URIs
            for rule in RULES:
                if rule.extensions and not f.path.lower().endswith(rule.extensions):
                    continue
                if rule.pattern.search(added.text):
                    findings.append(
                        Finding(rule.id, rule.severity, f.path, added.number, rule.message,
                                rule.suggestion, added.text.strip()[:160])
                    )
    findings.sort(key=lambda x: (-SEVERITY_ORDER[x.severity], x.path, x.line))
    return findings
