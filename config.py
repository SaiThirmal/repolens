"""Runtime configuration, read from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass
class Settings:
    github_token: str = field(repr=False, default_factory=lambda: os.getenv("GITHUB_TOKEN", ""))
    github_api_url: str = field(default_factory=lambda: os.getenv("GITHUB_API_URL", "https://api.github.com").rstrip("/"))   # GitHub Enterprise Server sets its own
    webhook_secret: str = field(repr=False, default_factory=lambda: os.getenv("GITHUB_WEBHOOK_SECRET", ""))
    anthropic_api_key: str = field(repr=False, default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", ""))
    # Model provider: anthropic, gemini, groq, openrouter, openai, ollama. Empty = pick from whichever key is set.
    llm_provider: str = field(default_factory=lambda: os.getenv("REPOLENS_LLM_PROVIDER", "").strip().lower())
    # Key for the chosen provider; the provider's own variable (GEMINI_API_KEY, GROQ_API_KEY, ...) also works.
    llm_api_key: str = field(repr=False, default_factory=lambda: os.getenv("REPOLENS_LLM_API_KEY", ""))
    # Any OpenAI-compatible endpoint (vLLM, LM Studio, a gateway). Overrides the provider's default URL.
    llm_base_url: str = field(default_factory=lambda: os.getenv("REPOLENS_LLM_BASE_URL", "").rstrip("/"))
    # Empty = the provider's default model.
    model: str = field(default_factory=lambda: os.getenv("REPOLENS_MODEL", ""))
    repo_path: str = field(default_factory=lambda: os.getenv("REPOLENS_REPO_PATH", "."))
    max_index_files: int = field(default_factory=lambda: int(os.getenv("REPOLENS_MAX_FILES", "3000")))
    bot_marker: str = "<!-- repolens -->"
    # --- deployment ---------------------------------------------------------------------
    # Shared secret for the dashboard and API. Browsers get a standard login prompt (any username,
    # the token as password); scripts can send `Authorization: Bearer <token>`.
    auth_token: str = field(repr=False, default_factory=lambda: os.getenv("REPOLENS_AUTH_TOKEN", ""))
    # Comma-separated Host headers to accept (blocks DNS rebinding). Empty = loopback names only
    # when bound to loopback, otherwise any.
    allowed_hosts: list[str] = field(default_factory=lambda: [h.strip() for h in os.getenv("REPOLENS_ALLOWED_HOSTS", "").split(",") if h.strip()])
    # Requests per minute per client for the expensive endpoints (ask, review, webhook). 0 disables.
    rate_limit: int = field(default_factory=lambda: int(os.getenv("REPOLENS_RATE_LIMIT", "30")))
    # Trust X-Forwarded-For from a reverse proxy (only enable when one really sits in front).
    trust_proxy: bool = field(default_factory=lambda: os.getenv("REPOLENS_TRUST_PROXY", "").lower() in {"1", "true", "yes"})
    # --- workspace (repositories added from the browser) -------------------------------------
    home: str = field(default_factory=lambda: os.getenv("REPOLENS_HOME", ""))
    clone_hosts: list[str] = field(default_factory=lambda: [h.strip().lower() for h in os.getenv("REPOLENS_CLONE_HOSTS", "github.com").split(",") if h.strip()])
    allow_local_paths: bool | None = field(default_factory=lambda: None if os.getenv("REPOLENS_ALLOW_LOCAL_PATHS") is None else os.getenv("REPOLENS_ALLOW_LOCAL_PATHS", "").lower() in {"1", "true", "yes"})
    clone_with_token: bool = field(default_factory=lambda: os.getenv("REPOLENS_CLONE_WITH_TOKEN", "").lower() in {"1", "true", "yes"})
    max_repos: int = field(default_factory=lambda: int(os.getenv("REPOLENS_MAX_REPOS", "25")))
    max_commits: int = field(default_factory=lambda: int(os.getenv("REPOLENS_MAX_COMMITS", "3000")))
    max_commits_hard: int = field(default_factory=lambda: int(os.getenv("REPOLENS_MAX_COMMITS_HARD", "20000")))   # most "read older history" can reach
    clone_timeout: int = field(default_factory=lambda: int(os.getenv("REPOLENS_CLONE_TIMEOUT", "300")))
    max_repo_mb: int = field(default_factory=lambda: int(os.getenv("REPOLENS_MAX_REPO_MB", "1000")))
    # Which plan this deployment runs (see plans.py). "open" allows every feature.
    plan: str = field(default_factory=lambda: os.getenv("REPOLENS_PLAN", "open"))
    log_level: str = field(default_factory=lambda: os.getenv("REPOLENS_LOG_LEVEL", "INFO").upper())
    log_json: bool = field(default_factory=lambda: os.getenv("REPOLENS_LOG_JSON", "").lower() in {"1", "true", "yes"})

    def entitlements(self):
        from .plans import entitlements_for

        return entitlements_for(self.plan)

    @property
    def llm_enabled(self) -> bool:
        from .llm import resolve_llm
        return resolve_llm(self) is not None
