"""The title helpers both products share (tts's faithful reads and rss-audio's weak sources).

| reply                                       | outcome                                             |
| `{"title": "..."}`, fenced or bare, quoted  | that title, cleaned                                  |
| not JSON, not an object, no usable title    | ``TitleError`` with ``model_schema_invalid``         |
| site suffix, boilerplate, markup, < 3 chars | cleaned away, or unusable                            |
| over ``MAX_TITLE_CHARS``                    | cut                                                  |
The role and the pipeline that picks its model are one name each, so both callers read the same tier.
"""
import json

import pytest

from pi_harness import EnrichmentConfigError, enrichment_tier, resolve_role
from pi_harness.roles import _TITLE_ROLE_PROMPT
from pi_harness.titles import (MAX_TITLE_CHARS, TITLE_PIPELINE, TITLE_ROLE, TITLE_TIMEOUT_S, TitleError,
                               clean_title, parse_title_reply)


@pytest.mark.parametrize("reply, title", [
    (json.dumps({"title": "Will Depue on evaluating models"}), "Will Depue on evaluating models"),
    ('```json\n{"title": "Will Depue on evaluating models"}\n```', "Will Depue on evaluating models"),
    ('{"title": "  \\"Quoted\\"  "}', "Quoted"),
    ('{"title": "Bottles shed particles - Wikipedia"}', "Bottles shed particles"),
])
def test_a_reply_yields_a_clean_title(reply, title):
    assert parse_title_reply(reply) == title


@pytest.mark.parametrize("reply", ["not json", "[]", '"a string"', '{"title": ""}', '{"title": "<b>x</b>"}',
                                   '{"title": "a"}', '{"headline": "no title"}', ""])
def test_an_unusable_reply_is_a_named_failure(reply):
    with pytest.raises(TitleError) as error:
        parse_title_reply(reply)
    assert error.value.error_class == "model_schema_invalid"


@pytest.mark.parametrize("raw, cleaned", [
    ("  A page - Wikipedia ", "A page"),
    ("Process note. I converted the source", ""),
    ("Table of contents", ""),
    ("{{template}}", "{{template}}"),   # a template line is heuristic_title's to skip, not a title's job
    ("Figure", ""),
    ("<p>markup</p>", ""),
    ("ok", ""),                       # two letters are not a title
    ("x" * (MAX_TITLE_CHARS + 50), "x" * MAX_TITLE_CHARS),
])
def test_clean_title_drops_what_is_not_a_title(raw, cleaned):
    assert clean_title(raw) == cleaned


def test_the_role_and_the_pipeline_are_one_name_each():
    """Both callers ask for the same role on the same tier, so one edit moves both models."""
    assert (TITLE_ROLE, TITLE_PIPELINE) == ("episode_title", "titles")
    assert enrichment_tier(TITLE_PIPELINE) == "haiku"
    config = resolve_role(TITLE_ROLE, tier=TITLE_PIPELINE and enrichment_tier(TITLE_PIPELINE))
    assert (config["provider"], config["model"], config["system_prompt"]) == (
        "claude", "claude-haiku-5-5", _TITLE_ROLE_PROMPT)
    assert 60 <= TITLE_TIMEOUT_S <= 900       # one call, bounded, and long enough for a slow turn


def test_an_enrichment_role_still_needs_its_tier():
    with pytest.raises(EnrichmentConfigError):
        resolve_role(TITLE_ROLE)


@pytest.mark.parametrize("shape", ["faithful read-aloud of the source text", "post text or description plus",
                                   "opening of its transcript"])
def test_the_prompt_fits_both_shapes(shape):
    assert shape in _TITLE_ROLE_PROMPT


def test_the_prompt_asks_for_one_short_json_reply():
    assert 'Reply with JSON only: {"title": "<title>"}' in _TITLE_ROLE_PROMPT
    assert "under 90 characters" in _TITLE_ROLE_PROMPT
    assert "Name the guest or speaker and the subject" in _TITLE_ROLE_PROMPT
