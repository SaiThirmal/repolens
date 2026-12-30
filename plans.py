"""Plans and entitlements: the one place that decides what a deployment may do.

Everything here is switched on by default. The open plan allows every feature with the limits from
the environment, so nothing is gated today. The seam exists so a hosted or commercial edition can
be added later without touching feature code:

* a gated capability asks ``entitlements.require("preflight")`` (or ``.allows(...)``) and nothing else;
* a plan is a name, a set of features and a set of limits, registered with :func:`register_plan`;
* a separate package can add plans (and billing, seats, SSO, ...) through the ``repolens.plugins``
  entry-point group; ``REPOLENS_PLAN`` picks which plan this deployment runs.

No billing, licensing or account code lives in this repository.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from importlib.metadata import entry_points

log = logging.getLogger("repolens.plans")

# Names of gated capabilities. Add a name here, then guard the code path with ``require``.
FEATURES = frozenset({
    "history", "review", "ask", "mcp", "dashboard",
    "preflight", "prediction", "simulator", "timeline",
    "multi_repo", "webhook",
})


class FeatureLocked(Exception):
    """The current plan does not include a feature or limit. Carries text that is safe to show a user."""

    def __init__(self, feature: str, message: str | None = None) -> None:
        self.feature = feature
        super().__init__(message or f"The {feature.replace('_', ' ')} feature is not part of this plan.")


@dataclass(frozen=True)
class Plan:
    name: str
    features: frozenset[str] = FEATURES
    limits: dict[str, int] = field(default_factory=dict)   # e.g. {"repos": 5}; absent = no limit


@dataclass
class Entitlements:
    plan: Plan

    def allows(self, feature: str) -> bool:
        return feature in self.plan.features

    def require(self, feature: str) -> None:
        if not self.allows(feature):
            raise FeatureLocked(feature)

    def limit(self, name: str, default: int) -> int:
        """The plan's cap for ``name``, or ``default`` (what the deployment is configured with) when it has none."""
        return min(default, self.plan.limits[name]) if name in self.plan.limits else default

    def describe(self) -> dict:
        return {"plan": self.plan.name, "features": sorted(self.plan.features), "limits": dict(self.plan.limits)}


_PLANS: dict[str, Plan] = {"open": Plan("open")}
_loaded = False


def register_plan(plan: Plan) -> None:
    _PLANS[plan.name] = plan


def _load_plugins() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    for ep in entry_points(group="repolens.plugins"):
        try:
            ep.load()()          # a plugin is a callable that calls register_plan(...) and similar hooks
        except Exception:        # a broken plugin must not take the server down
            log.exception("Plugin %s failed to load", ep.name)


def entitlements_for(plan_name: str = "open") -> Entitlements:
    _load_plugins()
    plan = _PLANS.get(plan_name or "open")
    if plan is None:
        log.warning("Unknown plan %r; using the open plan. Known plans: %s", plan_name, ", ".join(sorted(_PLANS)))
        plan = _PLANS["open"]
    return Entitlements(plan)
