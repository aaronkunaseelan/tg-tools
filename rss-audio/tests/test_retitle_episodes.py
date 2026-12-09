"""`retitle_episodes.py --feed audio [--dry-run]`: the weak episodes already published get a name.

| row                                       | outcome                                                     |
| `X | X - <post...>` (an X post)           | retitled from the stored script; the poster stays the channel |
| `telegram | <file name>.mp3` (an upload)  | retitled; the `telegram` channel is dropped                   |
| a publisher's title                       | never touched, not even listed                                 |
| the model fails / has no tier             | the deterministic cleanup, with its class in the line          |
| `--dry-run`                               | the same old -> new lines, and not one PUT                     |
| `--apply` (the unit's `--%i`)             | the same as no flag; with `--dry-run`, or another flag: exit 2 |

The title is built the way the publish path builds it (`pipeline.model_episode_title` over the row's
description and the opening of its stored script, `pipeline.fallback_title` when that fails), and the only
change written is `{"title": ...}` on `PUT /api/episodes/{id}`: no slug, no file, no date.
"""
import io
import json
import os
from types import SimpleNamespace
from unittest import mock

import pytest

import notes_job
import pipeline
import retitle_episodes
from config import load_settings
from pi_harness import StepResult

ENV = {"RSS_AUDIO_BASE_URL": "https://rss-feeds.stations.work", "RSS_AUDIO_B2_BUCKET": "example-audio",
       "HOME": os.environ.get("HOME", "/tmp"), "RSS_AUDIO_B2_REMOTE": "b2"}
SCRIPT = ("Will Depue joined me to talk about evaluation, the thing he did at OpenAI and now does on his own. "
          * 100)
SABRINA = ("Sabrina Halper | Sabrina Halper - New episode out now with @willdepue.   At 23, Will is a former "
           "OpenAI researcher who now builds ...")
POLICY = "telegram | how to build a policy school.mp3"
MTS = "MTS | MTS - FULL INTERVIEW: ..."
PICHAI = "Sources Podcast | Sundar Pichai on the future of search"
MODEL_TITLE = "Will Depue on evaluating models"


def row(id=11, slug="2026-11-24-undated-sabrina", title=SABRINA, description="New episode out now with @willdepue."):
    return {"id": id, "slug": slug, "title": title, "description": description, "pub_date": "2026-11-24T10:00:00Z",
            "speech_text_url": f"https://rss-feeds.stations.work/audio/episodes/{slug}.script.md"}


ROWS = [row(),
        row(id=12, slug="2026-11-25-undated-pichai", title=PICHAI, description="An interview about search."),
        row(id=13, slug="2026-11-26-undated-policy", title=POLICY, description=""),
        row(id=14, slug="2026-11-27-undated-mts", title=MTS, description="The full interview.")]


@pytest.fixture
def settings():
    with mock.patch.dict(os.environ, ENV, clear=True):
        return load_settings()


class Runner:
    """The title model: one reply (or one failure) for every row it is asked about."""

    def __init__(self, text=json.dumps({"title": MODEL_TITLE}), ok=True):
        self.text, self.ok, self.calls = text, ok, []

    def run(self, prompt, *, allow_tools, timeout_s, session_name=None, **kwargs):
        self.calls.append(prompt)
        return StepResult(self.text, 0.1, self.ok, "" if self.ok else "exit 1")


@pytest.fixture
def store(monkeypatch, settings):
    """The episode API, the store's script object and the title model, all faked; every call recorded."""
    seen = SimpleNamespace(api=[], scripts=[], runner=Runner(), stored=True, rows=list(ROWS))

    def api(settings, method, path, payload=None):
        seen.api.append((method, path, payload))
        return list(seen.rows) if method == "GET" else {}

    def download(settings, feed, name, dest):
        seen.scripts.append((feed, name))
        if not seen.stored:
            return False
        dest.write_text(SCRIPT, encoding="utf-8")
        return True

    monkeypatch.setattr(pipeline, "_api_json", api)
    monkeypatch.setattr(notes_job, "_download", download)
    monkeypatch.setattr(pipeline, "_title_runner", lambda work_dir, tier: seen.runner)
    seen.settings, seen.puts = settings, lambda: [call for call in seen.api if call[0] == "PUT"]
    return seen


def run(store, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = retitle_episodes.main(["--feed", "audio", *argv], settings=store.settings, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_a_dry_run_lists_old_to_new_and_puts_nothing(store):
    store.runner = Runner(ok=False)   # the deterministic cleanup, so the lines are exact
    code, out, _ = run(store, "--dry-run")
    assert code == 0 and store.puts() == []
    # a line is one line: the stored title's runs of spaces are collapsed, and newlines never appear
    assert (f"2026-11-24-undated-sabrina: {' '.join(SABRINA.split())} -> "
            "Sabrina Halper | New episode out now with @willdepue. [model_transient]") in out
    assert f"{POLICY} -> how to build a policy school [model_transient]" in out
    assert f"{MTS} -> MTS | FULL INTERVIEW [model_transient]" in out
    assert PICHAI not in out                                   # a publisher's title is not even listed
    assert "3 weak of 4 episodes, 3 retitled" in out and "dry run, nothing changed" in out


def test_the_model_names_them_and_one_put_carries_the_title_only(store):
    code, out, _ = run(store)
    assert code == 0 and len(store.runner.calls) == 3            # one call per weak episode, none for Pichai
    assert store.puts() == [
        ("PUT", "/api/episodes/11", {"title": f"Sabrina Halper | {MODEL_TITLE}"}),   # the poster stays
        ("PUT", "/api/episodes/13", {"title": MODEL_TITLE}),                        # the upload's channel goes
        ("PUT", "/api/episodes/14", {"title": f"MTS | {MODEL_TITLE}"}),
    ]
    assert store.scripts[0] == ("audio", "2026-11-24-undated-sabrina.script.md")
    # the model sees the post's text, then the stored script's opening
    assert "New episode out now with @willdepue." in store.runner.calls[0]
    assert "Will Depue joined me to talk about evaluation" in store.runner.calls[0]
    assert "3 retitled" in out and "written" in out


def test_a_missing_script_object_names_the_episode_from_its_description(store):
    store.stored = False
    code, out, err = run(store)
    assert code == 0 and len(store.runner.calls) == 3
    assert "is not in the store" in err and "3 retitled" in out


def test_a_title_that_would_not_change_puts_nothing(store):
    store.rows = [row(slug="2026-11-27-undated-mts", title="MTS | MTS - FULL INTERVIEW")]
    store.runner = Runner(text=json.dumps({"title": "MTS - FULL INTERVIEW"}))   # the stored title part
    code, out, _ = run(store)
    assert code == 0 and store.puts() == []
    assert "(unchanged)" in out and "1 unchanged" in out


@pytest.mark.parametrize("title, weak", [
    (SABRINA, True), (MTS, True), (POLICY, True), ("telegram | 01   Introduction to Koans   A Talk.mp3", True),
    ("Ryan Petersen | Ryan Petersen - Flexport's year", True),
    (PICHAI, False), ("Surveillance: Radio, Nov 3", False), ("Jane Doe", False), ("", False),
    ("Sundar Pichai on the future of search", False),
])
def test_the_weak_shapes_are_read_from_the_stored_title(title, weak):
    assert pipeline.is_weak_title(title) is weak


def test_a_bad_feed_is_a_named_failure(store):
    out, err = io.StringIO(), io.StringIO()
    code = retitle_episodes.main(["--feed", "nope"], settings=store.settings, out=out, err=err)
    assert code == 1 and "nope" in err.getvalue() and store.puts() == []


def test_the_unit_instance_is_the_flag_apply_writes_and_both_or_another_is_refused(store):
    """rss-audio-retitle@ runs `--%i`: @apply writes like no flag, @dry-run puts nothing, anything else exits 2."""
    code, out, _ = run(store, "--apply")
    assert code == 0 and len(store.puts()) == 3 and "written" in out
    assert run(store, "--dry-run", "--apply")[0] == 2 and run(store, "--now")[0] == 2
    assert len(store.puts()) == 3
