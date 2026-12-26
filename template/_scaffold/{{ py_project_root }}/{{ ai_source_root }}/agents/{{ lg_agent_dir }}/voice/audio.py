"""Audio seams for the text-turn voice surface: transcribe and speak, once per turn.

This is NOT duplex. One committed utterance goes in as bytes, one reply goes out as bytes;
there is no streaming, endpointing, barge-in or session lifetime (those belong to a design
where audio flows both ways, and `agent-voice.md` replaces the loop rules there). The
transcript is the audit trail: the text is what the rest of the surface sees.

What ships: two Protocols (`Transcriber`, `Speaker`), a pure decision (`decide`) and a
per-turn helper (`audio_turn`) a caller may use. Nothing in `voice/graph.py` calls it.
No provider ships: `RealTranscriber` and `RealSpeaker` refuse with `AudioNotConfigured`
while their setting is unset, and raise `NotImplementedError` when it is set. Fakes for
tests live in `tests/unit/agents/test_audio.py`, never here. No audio is stored.

Code decides, the model never does: the abstain / read-back / accept choice is `decide`,
on a confidence the provider reports, never one the model writes.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

# Not calibrated against any provider: a starting value, set per project.
MIN_CRITICAL_CONFIDENCE = 0.85

REFUSAL_LINE = "Sorry, I did not catch that. Could you say it again?"

TRANSCRIBE_SETTING = "AUDIO_TRANSCRIBE_PROVIDER"
SPEAK_SETTING = "AUDIO_SPEAK_PROVIDER"


class AudioNotConfigured(Exception):  # noqa: N818 - the name is the contract
    """A required audio setting is unset. Refuses; never widens access or spends."""

    def __init__(self, setting: str) -> None:
        super().__init__(f"audio is not configured: set {setting}")
        self.setting = setting


@dataclass(frozen=True)
class Hypothesis:
    text: str
    confidence: float


@dataclass(frozen=True)
class Transcript:
    """N-best hypotheses, best first, and the clip length in seconds."""

    hypotheses: tuple[Hypothesis, ...]
    audio_s: float = 0.0


class Transcriber(Protocol):
    def transcribe(self, audio: bytes, lang: str) -> Transcript: ...


class Speaker(Protocol):
    def speak(self, text: str, lang: str) -> bytes: ...


def confidence_from_logprob(avg_logprob: float) -> float:
    """Map a provider's average log-probability to a confidence in (0, 1].

    `exp(avg_logprob)` for a finite value <= 0. A positive or non-finite input is not a
    log-probability: NaN comes back so `decide` abstains. Nothing is clamped.
    """
    if not math.isfinite(avg_logprob) or avg_logprob > 0.0:
        return math.nan
    return math.exp(avg_logprob)


class RealTranscriber:
    """Stub: no provider ships. Refuses while unset (contract 6), no I/O either way."""

    def transcribe(self, audio: bytes, lang: str) -> Transcript:
        if not os.environ.get(TRANSCRIBE_SETTING, "").strip():
            raise AudioNotConfigured(TRANSCRIBE_SETTING)
        raise NotImplementedError("no provider wired")


class RealSpeaker:
    """Stub: no provider ships. Refuses while unset (contract 6), no I/O either way."""

    def speak(self, text: str, lang: str) -> bytes:
        if not os.environ.get(SPEAK_SETTING, "").strip():
            raise AudioNotConfigured(SPEAK_SETTING)
        raise NotImplementedError("no provider wired")


@dataclass(frozen=True)
class Accept:
    text: str


@dataclass(frozen=True)
class ReadBack:
    text: str
    confidence: float


@dataclass(frozen=True)
class AudioAbstain:
    reason: str


Decision = Accept | ReadBack | AudioAbstain


def decide(
    transcript: Transcript,
    *,
    critical: bool = True,
    min_confidence: float = MIN_CRITICAL_CONFIDENCE,
) -> Decision:
    """Accept, read back, or abstain on the top hypothesis. Pure; checks run in this order.

    `critical` defaults to True: an unmarked value is not trusted. A critical value is read
    back even at high confidence, so a wrong high-confidence hypothesis is never silently
    accepted.
    """
    if not transcript.hypotheses:
        return AudioAbstain("no hypothesis")
    top = transcript.hypotheses[0]
    c = top.confidence
    if not isinstance(c, (int, float)) or not math.isfinite(c) or not 0.0 <= c <= 1.0:
        return AudioAbstain("confidence not a valid probability")
    if not isinstance(top.text, str) or not top.text.strip():
        return AudioAbstain("empty transcript")
    if c < min_confidence:
        if critical:
            return AudioAbstain("low confidence on a critical value")
        return ReadBack(top.text, c)
    if critical:
        return ReadBack(top.text, c)
    return Accept(top.text)


@dataclass(frozen=True)
class AudioTurnResult:
    kind: str  # "reply" | "read_back" | "abstain"
    text: str
    audio: bytes
    reply_text: str | None = None


def audio_turn(
    transcriber: Transcriber,
    speaker: Speaker,
    audio: bytes,
    reply_fn: Callable[[str], str],
    lang: str,
    *,
    critical: bool = True,
    min_confidence: float = MIN_CRITICAL_CONFIDENCE,
) -> AudioTurnResult:
    """One committed turn: transcribe once, decide, reply, speak at most once.

    `reply_fn` takes the accepted text and returns the reply text (a caller adapts the
    surface's text-turn entry to this shape). Abstain and read-back skip it and speak a
    fixed line. A refusal from the transcriber (`AudioNotConfigured` and the like)
    propagates: nothing is spoken and nothing is invented.
    """
    transcript = transcriber.transcribe(audio, lang)
    decision = decide(transcript, critical=critical, min_confidence=min_confidence)
    if isinstance(decision, Accept):
        reply = reply_fn(decision.text)
        return AudioTurnResult("reply", reply, speaker.speak(reply, lang), reply)
    if isinstance(decision, ReadBack):
        line = f"I heard: {decision.text}. Is that right?"
        return AudioTurnResult("read_back", line, speaker.speak(line, lang))
    return AudioTurnResult("abstain", REFUSAL_LINE, speaker.speak(REFUSAL_LINE, lang))
