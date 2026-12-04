"""A weak source's episode title: an X post's poster and post, an uploaded file's name, are not names.

| source                                | outcome                                                     |
| X post, the model answers             | `Poster | <model title>` in the POST payload and the message |
| X post, the call fails                | `Poster | New episode out now with @willdepue.`, never `...`  |
| X post, the reply is unusable         | the same cleanup, `titleFallback: model_schema_invalid`     |
| X post, the tier file has no `titles` | the same cleanup, `titleFallback: enrichment_config`         |
| YouTube / publisher page              | untouched, with no title call at all                        |
| uploaded file, no job title           | `<model title>`, the `telegram` channel dropped             |
| any source with a job `title`         | that title, with no call                                    |

The model is one contained turn on the `titles` pipeline's tier (role `episode_title`, as tts): the post
text or description in full, then the transcript's opening. The slug and file names are built before it.
"""
import json
import os
from types import SimpleNamespace
from unittest import mock

import pytest

import pipeline
from config import load_settings
from pipeline import fallback_title, ingest_local_audio, ingest_url_with_metadata, is_weak_source, job_options
from pi_harness import StepResult

ENV = {"RSS_AUDIO_BASE_URL": "https://rss-feeds.stations.work", "RSS_AUDIO_B2_BUCKET": "example-audio",
       "HOME": os.environ.get("HOME", "/tmp"), "RSS_AUDIO_B2_REMOTE": "b2"}
X_URL = "https://x.com/sabrinahalper/status/1234567890"
YOUTUBE_URL = "https://www.youtube.com/watch?v=abc123"
# The live example (owner, 1 Dec): the stored title is the poster, then yt-dlp's truncated post text.
SABRINA_TITLE = "Sabrina Halper - New episode out now with @willdepue.   At 23, Will is a former OpenAI..."
SABRINA_POST = ("New episode out now with @willdepue.   At 23, Will is a former OpenAI researcher who now "
                "builds evaluation tools.")
TRANSCRIPT = ("Will Depue joined me to talk about evaluation, the thing he did at OpenAI and now does on his "
              "own. " * 200)
MODEL_TITLE = "Will Depue on evaluating models"


@pytest.fixture
def settings():
    with mock.patch.dict(os.environ, ENV, clear=True):
        return load_settings()


class Runner:
    """Records the prompt a real PiRunner would give `pi -p`, and answers, or fails, as told."""

    def __init__(self, text=json.dumps({"title": MODEL_TITLE}), ok=True, error="exit 1"):
        self.text, self.ok, self.error, self.calls = text, ok, error, []

    def run(self, prompt, *, allow_tools, timeout_s, session_name=None, **kwargs):
        self.calls.append({"prompt": prompt, "allow_tools": allow_tools, "timeout_s": timeout_s,
                           "session_name": session_name})
        return StepResult(self.text, 0.1, self.ok, "" if self.ok else self.error)


def title_model(monkeypatch, runner):
    """The title seam: the runner the feed asks for, and the tier it asked for."""
    tiers = []

    def factory(work_dir, tier):
        tiers.append(tier)
        return runner

    monkeypatch.setattr(pipeline, "_title_runner", factory)
    return tiers


@pytest.fixture
def feed(monkeypatch, settings, tmp_path):
    """A stubbed publish: the episode API, the shell, the download and speech-to-text; the title model is the
    test's. ``enrich`` False is enrichment switched off (no transcript, no model)."""
    seen = SimpleNamespace(api=[], argv=[], enrich=True, transcript=TRANSCRIPT,
                           settings=settings, root=tmp_path)

    def api(settings, method, path, payload=None):
        seen.api.append((method, path, payload))
        return [] if method == "GET" else {}

    def run(args, *, stage, timeout=None, cwd=None):
        seen.argv.append(args)
        if "json" in args:
            return SimpleNamespace(stdout=json.dumps({"streams": [{"codec_type": "audio"}],
                                                      "format": {"duration": "60"}}))
        return SimpleNamespace(stdout="60\n")

    monkeypatch.setattr(pipeline, "_api_json", api)
    monkeypatch.setattr(pipeline, "_run", run)
    monkeypatch.setattr(pipeline, "_download_url_to_mp3", lambda s, url, out, route: out.write_bytes(b"mp3"))
    monkeypatch.setattr(pipeline, "_convert_input_to_mp3", lambda s, source, out, stage: out.write_bytes(b"mp3"))
    monkeypatch.setattr(pipeline, "_transcribe", lambda *a: SimpleNamespace(
        text=seen.transcript, timed_transcript="{}", sha256="a" * 64, stt_engine=None) if seen.enrich else None)

    def meta(url=YOUTUBE_URL, **changes):
        fields = dict(title="Sundar Pichai on the future of search", channel="Sources Podcast",
                      description="An interview about search.", duration_seconds=1800,
                      published_human="Nov 30, 2026", source_url=url,
                      source_published_at="2026-11-30", date_basis="extractor_upload_date")
        fields.update(changes)
        return pipeline.EpisodeMetadata(**fields)

    def x_post(**changes):
        return meta(url=X_URL, title=SABRINA_TITLE, channel="Sabrina Halper", description=SABRINA_POST,
                    source_published_at=None, date_basis="unknown", **changes)

    def publish(metadata, **kwargs):
        return ingest_url_with_metadata(seen.settings, metadata.source_url, metadata,
                                        work_dir=tmp_path / "w", **kwargs)

    def upload(name="how to build a policy school.mp3", **kwargs):
        source = tmp_path / name
        source.write_bytes(b"audio")
        return ingest_local_audio(seen.settings, source, name, work_dir=tmp_path / "w2", **kwargs)

    seen.meta, seen.x_post, seen.publish, seen.upload = meta, x_post, publish, upload
    return seen


def posted(feed):
    (payload,) = [payload for method, _, payload in feed.api if method == "POST"]
    return payload


def test_an_x_post_is_named_by_the_model_on_the_titles_tier(monkeypatch, feed):
    runner = Runner()
    tiers = title_model(monkeypatch, runner)
    result = feed.publish(feed.x_post())
    payload = posted(feed)
    assert payload["title"] == f"Sabrina Halper | {MODEL_TITLE}"       # the poster is the channel
    assert result.title == MODEL_TITLE and result.hangups == ()
    assert MODEL_TITLE in pipeline.render_completion_message(result.title, result.public_url)
    assert MODEL_TITLE in pipeline.execution_result(result, X_URL).completion_html
    assert tiers == ["haiku"]                                          # titles -> haiku in the tier file
    (call,) = runner.calls
    assert call["allow_tools"] is False and call["session_name"] == "episode-title"
    # the post text in full, then the transcript's opening, and not the whole transcript
    assert call["prompt"].startswith("TITLE HINT (may be junk): Sabrina Halper")
    assert SABRINA_POST in call["prompt"] and "Will Depue joined me to talk about evaluation" in call["prompt"]
    assert call["prompt"].count("Will Depue joined me") < TRANSCRIPT.count("Will Depue joined me")
    assert len(call["prompt"]) <= pipeline.TITLE_INPUT_CHARS + 600


def test_a_publisher_title_is_left_alone_with_no_call(monkeypatch, feed):
    runner = Runner()
    tiers = title_model(monkeypatch, runner)
    result = feed.publish(feed.meta())
    # the publisher is the channel and the title is the source's own: neither is touched (the result carries
    # the title alone, as every publish does; the message names the episode the same way)
    assert posted(feed)["title"] == "Sources Podcast | Sundar Pichai on the future of search"
    assert result.title == "Sundar Pichai on the future of search"
    assert (runner.calls, tiers, result.hangups) == ([], [], ())


def test_a_failed_title_call_publishes_the_cleaned_post(monkeypatch, feed):
    """The acceptance example: never the raw title, never ending in `...`, and the class in the job result."""
    title_model(monkeypatch, Runner(ok=False))
    result = feed.publish(feed.x_post())
    assert posted(feed)["title"] == "Sabrina Halper | New episode out now with @willdepue."
    assert result.title == "New episode out now with @willdepue."
    assert not posted(feed)["title"].endswith(("...", "…"))
    assert result.hangups == ("titleFallback: model_transient",)
    assert pipeline.execution_result(result, X_URL).hangups == ("titleFallback: model_transient",)
    assert "New episode out now with @willdepue." in pipeline.render_completion_message(result.title,
                                                                                        result.public_url)


@pytest.mark.parametrize("reply, error_class", [("not json at all", "model_schema_invalid"),
                                                ('{"title": "<b>cleaned</b>"}', "model_schema_invalid"),
                                                ('{"title": ""}', "model_schema_invalid"),
                                                ('{"headline": "no title"}', "model_schema_invalid")])
def test_an_unusable_reply_falls_back_with_its_class(monkeypatch, feed, reply, error_class):
    title_model(monkeypatch, Runner(text=reply))
    result = feed.publish(feed.x_post())
    assert posted(feed)["title"] == "Sabrina Halper | New episode out now with @willdepue."
    assert result.hangups == (f"titleFallback: {error_class}",)


def test_a_tier_file_without_titles_falls_back_instead_of_failing(monkeypatch, feed, enrichment_tiers):
    """A title is never worth the publish: the missing tier is named, the cleaned post goes out."""
    enrichment_tiers.write_text(json.dumps({"episodes": "haiku"}))
    title_model(monkeypatch, Runner())
    result = feed.publish(feed.x_post())
    assert posted(feed)["title"] == "Sabrina Halper | New episode out now with @willdepue."
    assert result.hangups == ("titleFallback: enrichment_config",)


def test_a_fenced_json_reply_is_read(monkeypatch, feed):
    title_model(monkeypatch, Runner(text='```json\n{"title": "%s"}\n```' % MODEL_TITLE))
    feed.publish(feed.x_post())
    assert posted(feed)["title"] == f"Sabrina Halper | {MODEL_TITLE}"


def test_an_uploaded_file_drops_the_telegram_channel(monkeypatch, feed):
    runner = Runner()
    title_model(monkeypatch, runner)
    result = feed.upload()
    assert posted(feed)["title"] == MODEL_TITLE and result.title == MODEL_TITLE
    # there is no description: the file name is the hint, the transcript opening is the rest
    assert runner.calls[0]["prompt"].startswith("TITLE HINT (may be junk): how to build a policy school.mp3")


def test_an_upload_names_itself_from_the_file_name_without_a_model(monkeypatch, feed):
    title_model(monkeypatch, Runner(ok=False))
    result = feed.upload()
    assert posted(feed)["title"] == "how to build a policy school"
    assert result.hangups == ("titleFallback: model_transient",)


def test_with_enrichment_off_no_model_is_asked(monkeypatch, feed):
    with mock.patch.dict(os.environ, {**ENV, "RSS_AUDIO_ENRICHMENT_ENABLED": "0"}, clear=True):
        feed.settings = load_settings()
    feed.enrich = False
    runner = Runner()
    tiers = title_model(monkeypatch, runner)
    result = feed.publish(feed.x_post())
    assert posted(feed)["title"] == "Sabrina Halper | New episode out now with @willdepue."
    assert (runner.calls, tiers, result.hangups) == ([], [], ())


@pytest.mark.parametrize("upload", [False, True])
def test_a_job_title_wins_and_costs_no_call(monkeypatch, feed, upload):
    runner = Runner()
    tiers = title_model(monkeypatch, runner)
    options = job_options({"title": "A whole title"})
    result = feed.upload(options=options) if upload else feed.publish(feed.x_post(), options=options)
    assert (posted(feed)["title"], result.title) == ("A whole title", "A whole title")
    assert (runner.calls, tiers) == ([], [])


def test_the_transcript_is_only_read_when_speech_to_text_ran(monkeypatch, feed):
    feed.enrich = False
    runner = Runner()
    title_model(monkeypatch, runner)
    feed.publish(feed.x_post())
    (call,) = runner.calls
    assert "TRANSCRIPT OPENING:" not in call["prompt"] and SABRINA_POST in call["prompt"]


@pytest.mark.parametrize("url", [X_URL, "https://twitter.com/someone/status/1", "https://mobile.x.com/a/status/2"])
def test_the_x_and_twitter_hosts_are_weak(url):
    assert is_weak_source(url) is True


@pytest.mark.parametrize("url", [YOUTUBE_URL, "https://podcasts.apple.com/us/podcast/x/id1",
                                 "https://x.example.com/a", "https://example.com/x.com/post", None, ""])
def test_every_other_host_names_its_own_episode(url):
    assert is_weak_source(url) is False


@pytest.mark.parametrize("title, channel, expected", [
    # the acceptance example, with the post's own truncation
    (SABRINA_TITLE, "Sabrina Halper", "New episode out now with @willdepue."),
    ("Ti Morse - My first interview with @lrocket…", "Ti Morse", "My first interview with @lrocket"),
    ("BOOTOSHI 👑 - THE MOST IMPORTANT ALPHA…", "BOOTOSHI 👑", "THE MOST IMPORTANT ALPHA"),
    ("酷酷熊 - 讲真，听完苏姿丰在台大的分享…", "酷酷熊", "讲真，听完苏姿丰在台大的分享"),
    ("how to build a policy school.mp3", "", "how to build a policy school"),
    ("01   Introduction to Koans   A Talk.mp3", "telegram", "01 Introduction to Koans A Talk"),
    ("Ryan Petersen - Flexport's year", "Someone Else", "Ryan Petersen - Flexport's year"),
    ("-", "", "Episode"),
])
def test_the_cleanup_never_ends_in_an_ellipsis_and_never_is_empty(title, channel, expected):
    assert fallback_title(title, channel) == expected


def test_the_cleanup_cuts_a_long_run_on_a_word_boundary():
    text = ("A very long post about shipping containers, freight rates and the state of global trade in a year "
            * 3).strip()
    title = fallback_title(text)
    assert len(title) <= pipeline.FALLBACK_TITLE_CHARS and not title.endswith(("...", "…", ",", " "))
    assert text.startswith(title) and text[len(title)] == " "
