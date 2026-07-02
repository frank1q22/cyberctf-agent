"""Preflight plugin registry for the initial project phase.

Before the model-driven bootstrap runs, the dispatcher seeds the graph with
cheap, deterministic signals: a category hint (``classify``) and, for HTTP
origins, a richer web probe (``web_probe``). Historically these two were wired
directly into the scheduler with bespoke methods and per-plugin idempotency
sets, which made adding a third preflight (e.g. a TCP/banner probe or a nmap
seed) a scheduler edit.

This module turns preflights into a small registry of plugins behind a single
``PreflightResult`` contract. Each plugin is a pure-ish producer: given the
project and config it returns hints plus an optional seed fact (and optional
project completion). The scheduler owns all graph writes via one generic apply
routine, so plugins never touch the API client and stay trivially testable.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from frank1q22.dispatcher.ctf.classify import CLASSIFY_MARKER, classify_challenge
from frank1q22.dispatcher.ctf.web_probe import (
    AUTOPROBE_MARKER,
    WebProbeResult,
    run_web_auto_probe,
)
from frank1q22.server.models import ProjectDetail

LOG = logging.getLogger(__name__)

AUTOPROBE_INTENT_DESCRIPTION = "dispatcher web autoprobe"
AUTOPROBE_CREATOR = "dispatcher.autoprobe"
CLASSIFY_CREATOR = "dispatcher.classify"
HUMAN_CATEGORY_HINT_PREFIX = "人工选择的初始题型"


@dataclass(slots=True)
class PreflightResult:
    """Graph mutations a preflight plugin wants applied.

    ``hints`` are written as project hints. When ``fact_description`` is set the
    scheduler opens an intent from ``origin``, concludes it into a fact, and (if
    ``complete_description`` is set) marks the project complete from that fact.
    ``category`` is informational and only used for logging.
    """

    hints: list[str] = field(default_factory=list)
    fact_description: str | None = None
    complete_description: str | None = None
    intent_description: str = AUTOPROBE_INTENT_DESCRIPTION
    creator: str = CLASSIFY_CREATOR
    category: str | None = None


def _origin_of(project: ProjectDetail) -> str:
    return next((fact.description for fact in project.facts if fact.id == "origin"), "")


class PreflightPlugin(ABC):
    """A deterministic seed step run once per project before bootstrap."""

    name: str = "preflight"

    def enabled(self, config) -> bool:  # noqa: ANN001 - DispatchConfig, avoid import cycle
        return True

    @abstractmethod
    def already_recorded(self, project: ProjectDetail) -> bool:
        """True when this plugin's output is already present in the graph."""

    @abstractmethod
    def produce(self, project: ProjectDetail, config) -> PreflightResult | None:  # noqa: ANN001
        """Return graph mutations, or ``None`` to write nothing."""


class ClassifyPlugin(PreflightPlugin):
    name = "classify"

    def already_recorded(self, project: ProjectDetail) -> bool:
        return any(
            hint.content.startswith(CLASSIFY_MARKER)
            or hint.content.startswith(HUMAN_CATEGORY_HINT_PREFIX)
            for hint in project.hints
        )

    def produce(self, project: ProjectDetail, config) -> PreflightResult | None:  # noqa: ANN001
        result = classify_challenge(_origin_of(project))
        if result.hint is None:
            LOG.info(
                "challenge classified project=%s category=%s (no opening hint)",
                project.project.id,
                result.category,
            )
            return PreflightResult(category=result.category, creator=CLASSIFY_CREATOR)
        return PreflightResult(
            hints=[result.hint],
            creator=CLASSIFY_CREATOR,
            category=result.category,
        )


class WebProbePlugin(PreflightPlugin):
    name = "web_probe"

    def enabled(self, config) -> bool:  # noqa: ANN001
        return bool(config.runtime.auto_probe)

    def already_recorded(self, project: ProjectDetail) -> bool:
        if any(hint.content.startswith(AUTOPROBE_MARKER) for hint in project.hints):
            return True
        return any(intent.creator == AUTOPROBE_CREATOR for intent in project.intents)

    def produce(self, project: ProjectDetail, config) -> PreflightResult | None:  # noqa: ANN001
        origin = _origin_of(project)
        LOG.info(
            "running web autoprobe project=%s timeout=%ss origin=%s",
            project.project.id,
            config.runtime.auto_probe_timeout,
            origin,
        )
        try:
            result = run_web_auto_probe(origin, timeout_seconds=config.runtime.auto_probe_timeout)
        except Exception:
            LOG.exception("web autoprobe crashed project=%s", project.project.id)
            result = WebProbeResult(
                hints=[f"{AUTOPROBE_MARKER} Web preflight crashed; continue with model-driven bootstrap."]
            )
        return PreflightResult(
            hints=list(result.hints),
            fact_description=result.fact_description,
            complete_description=result.complete_description,
            intent_description=AUTOPROBE_INTENT_DESCRIPTION,
            creator=AUTOPROBE_CREATOR,
        )


def default_preflight_plugins() -> list[PreflightPlugin]:
    """Ordered preflight plugins; classify seeds context before the web probe."""
    return [ClassifyPlugin(), WebProbePlugin()]
