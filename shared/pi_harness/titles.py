"""Episode-title helpers shared by the tts reader and the rss-audio pipeline.

Both products let a model name an episode with one contained harness turn on the ``titles`` pipeline's
tier (role ``episode_title``; X-104.3 in tts, the weak feeds in rss-audio). What the reply must be, and
what makes a reply unusable, is one rule, so it lives here: the callers differ only in what they show
the model and in what covers a failed call.
"""
from __future__ import annotations

import json
import re
from typing import Any

MAX_TITLE_CHARS = 120
# The pi_harness role that names an episode, and the pipeline whose tier in the enrichment tier file
# picks its model. Read the tier once at the start of a job (``enrichment_tier``), never here.
TITLE_ROLE = "episode_title"
TITLE_PIPELINE = "titles"
# One call over a source's first page, or over a post and a transcript opening; answers in seconds.
TITLE_TIMEOUT_S = 300

_SITE_SUFFIX_RE = re.compile(r"\s*[-–—|]\s*(wikipedia|wikipedia, the free encyclopedia)\s*$", re.IGNORECASE)
_BOILERPLATE_PREFIXES = ("process note", "table of contents", "skip to content", "source:", "converted the source")
_BOILERPLATE_EXACT = {"figure", "concept paper", "mdpi", "entropy", "check for updates"}
_MARKUP_RE = re.compile(r"<!--|-->|<\/?[A-Za-z][^>]*>")


class TitleError(RuntimeError):
    """The title call failed; ``error_class`` is the job's failure class (tts_worker.failure_policy)."""

    def __init__(self, error_class: str, message: str) -> None:
        super().__init__(message)
        self.error_class = error_class


def _strip_code_fence(text: str) -> str:
    value = text.strip()
    if value.startswith("```") and "\n" in value:
        value = value.split("\n", 1)[1]
        if value.rstrip().endswith("```"):
            value = value.rstrip()[:-3]
    return value.strip()


def parse_title_reply(text: str) -> str:
    """The reply's title, cleaned; an unusable reply is a named failure."""
    cleaned = _strip_code_fence(text)
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise TitleError("model_schema_invalid", "title reply was not JSON: %s" % cleaned[:200]) from exc
    if not isinstance(payload, dict):
        raise TitleError("model_schema_invalid", "title reply was not a JSON object: %s" % cleaned[:200])
    title = clean_title(payload.get("title"))
    if not title:
        raise TitleError("model_schema_invalid", "title reply held no usable title: %s" % cleaned[:200])
    return title


def clean_title(raw: Any) -> str:
    text = re.sub(r"\s+", " ", str(raw or "")).strip().strip("\"'").strip()
    if _MARKUP_RE.search(text):
        return ""
    text = _SITE_SUFFIX_RE.sub("", text)
    folded = text.casefold()
    if sum(1 for ch in text if ch.isalnum()) < 3:
        return ""
    if folded in _BOILERPLATE_EXACT or any(folded.startswith(prefix) for prefix in _BOILERPLATE_PREFIXES):
        return ""
    return text[:MAX_TITLE_CHARS].rstrip()
