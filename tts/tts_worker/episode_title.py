"""Episode title resolution for faithful reads.

The explain path gets a model-authored title; faithful reads historically fell
back to raw source metadata or the first line of the markdown, which produced
feed items like "---", "Process note. I converted the source ..." and
"<page> - Wikipedia". A faithful read now names its episode with one contained
harness turn on the tier the enrichment tier file gives the ``titles`` pipeline
(``pi_harness``; role ``episode_title``, X-104.3).

A title is never worth the episode: a failed call or an unusable reply raises
``TitleError`` with a named ``error_class``, and ``resolve_title`` publishes
under the deterministic ``heuristic_title`` instead, recording the class as a
title fallback the job result carries (C4 of the 7af619b..aa52235 review).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

# What a title reply must be, and what makes one unusable, is the rss-audio pipeline's rule too
# (shared/pi_harness/titles.py); the role and the tier pipeline it runs on come from there as well.
from pi_harness.titles import (TITLE_ROLE, TITLE_TIMEOUT_S, TitleError, clean_title,
                               parse_title_reply)

logger = logging.getLogger(__name__)

_EXCERPT_CHARS = 6000


def heuristic_title(source_md: Path, meta: dict[str, Any]) -> str:
    """The deterministic title this module produced before X-104.3: metadata, then headings, then the first
    usable line. It never fails and never returns empty."""
    title = clean_title(meta.get("title"))
    if title:
        return title
    lines = source_md.read_text(encoding="utf-8").splitlines()
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            key, separator, value = line.partition(":")
            if separator and key.strip().lower() == "title":
                title = clean_title(value)
                if title:
                    return title
    # Prefer authored headings over arbitrary OCR/layout lines.
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("#"):
            continue
        title = clean_title(stripped.lstrip("#"))
        if title:
            return title
    for line in lines:
        stripped = line.strip()
        if stripped in {"---", "..."} or stripped.startswith("{{"):
            continue
        title = clean_title(stripped)
        if title:
            return title
    return "TTS episode"


def llm_title(source_text: str, hint: str, *, runner) -> str:
    """One harness call names the episode; failures raise ``TitleError``."""
    prompt = f"TITLE HINT (may be junk): {hint}\n\nSOURCE TEXT:\n{source_text[:_EXCERPT_CHARS]}"
    result = runner.run(prompt, allow_tools=False, timeout_s=TITLE_TIMEOUT_S,
                        session_name="episode-title")
    if not result.ok:
        raise TitleError("model_transient", "title call failed: %s" % result.error)
    return parse_title_reply(result.text)


def resolve_title(source_md: Path, meta: dict[str, Any], *, runner, title_hint: Any = None,
                  notes: list[str] | None = None) -> str:
    """An explicit title hint wins; otherwise one model call on ``runner`` names the episode.

    A failed or unusable reply is not fatal: the deterministic title covers it, and ``notes`` (when
    given) receives one ``titleFallback: <error_class>`` line for the job result. Faithful reads are
    admitted with one attempt, so a title failure that reached the job would lose the episode.
    """
    explicit = clean_title(title_hint)
    if explicit:
        return explicit
    fallback = heuristic_title(source_md, meta)
    hint = str(meta.get("title") or "").strip() or fallback
    try:
        return llm_title(source_md.read_text(encoding="utf-8"), hint, runner=runner)
    except TitleError as exc:
        logger.warning("episode title call failed (%s): %s; publishing as %r",
                       exc.error_class, exc, fallback)
        if notes is not None:
            notes.append("titleFallback: %s (%s)" % (exc.error_class, fallback))
        return fallback
