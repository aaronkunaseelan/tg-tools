"""Meeting chunks reach m3-asr with the dictation vocabulary off, as episode enrichment does (X-76, O-371).

| case                | self-hosted call                                              |
| endpoint configured | one call per chunk, in order, each with vocab="none"          |
| the whole batch     | covers the chunk file, the model label, the provider          |

The module is a stand-in for transcribe-audio/transcribe.py: no network, no audio.
"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import transcribe_endpoint

CONFIG = NS(model="parakeet-ultra")
LABEL = "parakeet-ultra@fluidaudio-0.18.0"


class FakeTranscribeAudio:
    """Records every self-hosted call (positional args and kwargs) and answers with a transcript."""

    SELF_HOSTED_PROVIDER = "self-hosted"

    def __init__(self):
        self.calls: list[NS] = []

    def _load_local_env(self):
        pass

    def load_self_hosted_config(self):
        return CONFIG

    def transcribe_self_hosted(self, config, audio_path, **kwargs):
        self.calls.append(NS(config=config, audio_path=audio_path, kwargs=kwargs))
        return (f"transcript of {Path(audio_path).name}", LABEL, {})

    def format_transcript(self, text):
        return text


class MeetingVocab(unittest.TestCase):
    def test_every_self_hosted_chunk_sends_vocab_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = tuple(Path(tmp) / f"chunk-{index}.mp3" for index in range(3))
            for path in paths:
                path.write_bytes(b"\x00\xffaudio")
            fake = FakeTranscribeAudio()
            with patch.object(transcribe_endpoint, "_load_transcribe_audio", return_value=fake):
                batch = transcribe_endpoint.transcribe_chunks(
                    settings=NS(transcribe_model="gpt-4o-mini-transcribe", transcribe_jobs=3),
                    chunk_paths=paths,
                )

        self.assertEqual(transcribe_endpoint.MEETING_VOCAB, "none")
        self.assertEqual(len(fake.calls), len(paths))
        self.assertEqual([call.audio_path for call in fake.calls], [str(path) for path in paths])
        self.assertEqual([call.kwargs for call in fake.calls], [{"vocab": "none"}] * len(paths))
        self.assertTrue(all(call.config is CONFIG for call in fake.calls))
        self.assertEqual(batch.provider, "self-hosted")
        self.assertEqual(batch.model, LABEL)
        self.assertEqual([chunk.text for chunk in batch.chunks],
                         [f"transcript of chunk-{index}.mp3" for index in range(3)])


if __name__ == "__main__":
    unittest.main()
