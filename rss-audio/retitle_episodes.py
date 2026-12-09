"""Give the weak episodes already in a feed a model-written title, by slug, without refetching anything.

    retitle_episodes.py --feed audio [--dry-run]

The publish path names a weak source's episode as it publishes it (an X post's poster and post, an uploaded
file's name: ``pipeline._weak_title``). This one-off reaches the episodes already published before that step
existed: it reads each row, keeps the ones whose stored title is a weak shape (``X | X - <post...>``, a bare
``.mp3`` file name, ``telegram | <file name>``: ``pipeline.is_weak_title``), names it again from the stored
script (the B2 script object, its opening) and the row's description, and ``PUT /api/episodes/{id}`` the title
only (``notes_job._put``). Nothing else about the episode changes: not its slug, not its files, not its date.

Dry run by default is the opposite of ``rebuild.py``: without ``--dry-run`` this PUTs. ``--dry-run`` prints the
same old -> new lines and changes nothing, which is how the first run is meant to be read.

A title is never worth an episode: a failed call, an unusable reply or a missing model tier leaves the
deterministic cleanup (``pipeline.fallback_title``) as the new title, says which class fell back, and the run
goes on. The exit status is 0 unless the episode list or a PUT could not be read/written (1), or the arguments
were wrong (2). Nothing printed here holds an environment value or a token.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlencode, urlsplit

import notes_job
import pipeline
from config import Settings, load_settings

USAGE = "retitle_episodes.py --feed audio [--dry-run]"


def feed_episodes(settings: Settings, feed: str) -> list[dict]:
    """Every row of one feed (the episode list API), weak or not."""
    pipeline.feed_spec(feed)
    rows = pipeline._api_json(settings, "GET", "/api/episodes?" + urlencode({"feed": feed}))
    if not isinstance(rows, list):
        raise pipeline.PipelineError("api", "Episode list returned unexpected payload")
    return [row for row in rows if isinstance(row, dict)]


def stored_script(settings: Settings, feed: str, row: Mapping[str, Any], work: Path,
                  err) -> str | None:
    """The episode's stored script text (the B2 object its ``speech_text_url`` names), or None with a line.

    A row without a script has none; an unreadable store says so and the title comes from the description
    alone, which is what the publish path does when speech-to-text produced nothing.
    """
    url = str(row.get("speech_text_url") or "")
    name = Path(urlsplit(url).path).name
    if not name:
        return None
    dest = work / name
    try:
        if not notes_job._download(settings, feed, name, dest):
            print(f"retitle_episodes: {row.get('slug')}: {name} is not in the store; naming it from its "
                  f"description alone", file=err)
            return None
        return dest.read_text(encoding="utf-8")
    except Exception as exc:   # a store blip must not stop the rest of the feed
        print(f"retitle_episodes: {row.get('slug')}: could not read {name} "
              f"({type(exc).__name__}); naming it from its description alone", file=err)
        return None


def retitled(settings: Settings, feed: str, row: Mapping[str, Any], work: Path, err) -> tuple[str, str | None]:
    """The row's new title (published shape: ``channel | <title>``, or the title alone for an upload) and the
    error class of a fallen-back title call, if any."""
    channel, title_part = pipeline.split_weak_title(str(row.get("title") or ""))
    script = stored_script(settings, feed, row, work, err)
    title, error_class = pipeline.model_episode_title(
        str(row.get("title") or ""), str(row.get("description") or ""), script,
        work_dir=work, enabled=settings.enrichment_enabled)
    body = title or pipeline.fallback_title(title_part, channel)
    if channel and channel.casefold() != pipeline.UPLOAD_CHANNEL:
        return f"{channel} | {body}", error_class
    return body, error_class


def retitle(settings: Settings, feed: str, episodes: list[dict], *, dry_run: bool, out, err) -> dict[str, int]:
    """Retitle every weak row; a dry run prints the same lines and PUTs nothing."""
    counts = {"weak": 0, "changed": 0, "same": 0}
    with tempfile.TemporaryDirectory(prefix="rss-audio-retitle-") as workdir:
        work = Path(workdir)
        for row in episodes:
            old = " ".join(str(row.get("title") or "").split())
            if not pipeline.is_weak_title(old):
                continue
            counts["weak"] += 1
            new, error_class = retitled(settings, feed, row, work, err)
            note = f" [{error_class}]" if error_class else ""
            if new == old:
                counts["same"] += 1
                print(f"{row.get('slug')}: {old} (unchanged){note}", file=out)
                continue
            counts["changed"] += 1
            print(f"{row.get('slug')}: {old} -> {new}{note}", file=out)
            if dry_run:
                continue
            pipeline._api_json(settings, "PUT", f"/api/episodes/{row.get('id')}", {"title": new})
    return counts


def main(argv: list[str] | None = None, *, settings: Settings | None = None,
         out=None, err=None) -> int:
    parser = argparse.ArgumentParser(prog="retitle_episodes.py", description=USAGE)
    parser.add_argument("--feed", default="audio", help="the feed whose weak episodes are retitled (default audio)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print old -> new and change nothing")
    mode.add_argument("--apply", action="store_true", help="write the new titles (the default; named so the "
                      "rss-audio-retitle@ unit's instance is the flag: --%%i)")
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:   # argparse has already said what was wrong
        return 2 if exc.code else 0
    out, err = out or sys.stdout, err or sys.stderr
    if settings is None:   # the environment holds credentials: name the type only
        try:
            settings = load_settings()
        except Exception as exc:
            print(f"retitle_episodes: settings unreadable ({type(exc).__name__})", file=err)
            return 1
    try:
        episodes = feed_episodes(settings, args.feed)
        counts = retitle(settings, args.feed, episodes, dry_run=args.dry_run, out=out, err=err)
    except pipeline.PipelineError as exc:
        print(f"retitle_episodes: {exc.stage}: {exc}", file=err)
        return 1
    except Exception as exc:
        print(f"retitle_episodes: {type(exc).__name__}: {exc}", file=err)
        return 1
    mode = "dry run, nothing changed" if args.dry_run else "written"
    print(f"retitle_episodes: feed {args.feed}: {counts['weak']} weak of {len(episodes)} episodes, "
          f"{counts['changed']} retitled, {counts['same']} unchanged ({mode})", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
