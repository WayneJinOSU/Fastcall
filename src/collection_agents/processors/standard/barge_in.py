import logging
import os
import re
import time
import unicodedata
from collections import OrderedDict, deque
from dataclasses import dataclass

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InterimTranscriptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMTextFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from collection_agents.processors.standard.acoustic_evidence import AcousticEvidenceProcessor

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BargeInGateSettings:
    mode: str = "off"
    acoustic_enabled: bool = True
    interim_stable_ms: int = 150
    min_han_chars: int = 2
    min_latin_words: int = 2
    echo_min_han_chars: int = 4
    echo_min_latin_words: int = 3
    echo_min_score: float = 0.85
    noise_margin_db: float = 10.0
    baseline_max_drop_db: float = 12.0

    @classmethod
    def from_env(cls):
        mode = os.getenv("STANDARD_BARGE_IN_GATE_MODE", "off").strip().lower()
        if mode not in {"off", "shadow", "enforce"}:
            raise ValueError("STANDARD_BARGE_IN_GATE_MODE must be off, shadow, or enforce")
        return cls(
            mode=mode,
            acoustic_enabled=_env_bool("STANDARD_BARGE_IN_ACOUSTIC_ENABLED", True),
            interim_stable_ms=_env_int("STANDARD_BARGE_IN_INTERIM_STABLE_MS", 150),
            min_han_chars=_env_int("STANDARD_BARGE_IN_MIN_HAN_CHARS", 2),
            min_latin_words=_env_int("STANDARD_BARGE_IN_MIN_LATIN_WORDS", 2),
            echo_min_score=_env_float("STANDARD_BARGE_IN_ECHO_MIN_SCORE", 0.85),
            noise_margin_db=_env_float("STANDARD_BARGE_IN_NOISE_MARGIN_DB", 10.0),
            baseline_max_drop_db=_env_float("STANDARD_BARGE_IN_BASELINE_MAX_DROP_DB", 12.0),
        )


@dataclass(frozen=True)
class EchoMatch:
    score: float
    confirmed: bool


@dataclass
class _TTSUtterance:
    text: str
    updated_at: float


@dataclass
class _Candidate:
    segment_id: int
    created_at: float
    status: str = "pending"
    reason: str = "collecting"
    stable_text: str = ""
    stable_since: float | None = None
    final_seen: bool = False
    echo_score: float | None = None
    interim_text: str = ""


class TTSTextReferenceProcessor(FrameProcessor):
    def __init__(
        self,
        *,
        max_age_sec: float = 2.0,
        echo_min_score: float = 0.85,
        echo_min_han_chars: int = 4,
        echo_min_latin_words: int = 3,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._max_age_sec = max_age_sec
        self._echo_min_score = echo_min_score
        self._echo_min_han_chars = echo_min_han_chars
        self._echo_min_latin_words = echo_min_latin_words
        self._utterances = deque(maxlen=8)
        self._current_utterance = None
        self._bot_speaking = False

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, LLMFullResponseStartFrame):
            self._start_utterance()
        elif isinstance(frame, LLMTextFrame) and not frame.skip_tts:
            if self._current_utterance is None:
                self._start_utterance()
            self._current_utterance.text += frame.text
            self._current_utterance.updated_at = time.monotonic()
        elif isinstance(frame, LLMFullResponseEndFrame):
            self._current_utterance = None
        elif isinstance(frame, TTSSpeakFrame):
            self._current_utterance = None
            if self._utterances and _normalize_text(frame.text) in _normalize_text(self._utterances[-1].text):
                self._utterances[-1].updated_at = time.monotonic()
            else:
                self._append_utterance(frame.text)
        elif isinstance(frame, LLMMessagesAppendFrame) and not frame.run_llm:
            for message in frame.messages:
                if message.get("role") == "assistant":
                    self._append_utterance(str(message.get("content") or ""))
        elif isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
            if self._utterances:
                self._utterances[-1].updated_at = time.monotonic()
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
            if self._utterances:
                self._utterances[-1].updated_at = time.monotonic()
        elif isinstance(frame, (EndFrame, CancelFrame)):
            self._utterances.clear()
            self._current_utterance = None
            self._bot_speaking = False

        await self.push_frame(frame, direction)

    def match(self, text: str) -> EchoMatch:
        candidate_tokens = _text_tokens(text)
        if not candidate_tokens:
            return EchoMatch(0.0, False)
        reference_tokens = _text_tokens(self.reference_text())
        if not reference_tokens:
            return EchoMatch(0.0, False)
        ngram_size = 3 if _contains_han(text) else 2
        effective_size = min(ngram_size, len(candidate_tokens), len(reference_tokens))
        candidate_ngrams = _ngrams(candidate_tokens, effective_size)
        reference_ngrams = set(_ngrams(reference_tokens, effective_size))
        if not candidate_ngrams or not reference_ngrams:
            return EchoMatch(0.0, False)
        score = sum(ngram in reference_ngrams for ngram in candidate_ngrams) / len(candidate_ngrams)
        return EchoMatch(score, self._has_echo_length(text) and score >= self._echo_min_score)

    def reference_text(self):
        if not self._utterances:
            return ""
        latest = self._utterances[-1]
        if self._bot_speaking or time.monotonic() - latest.updated_at <= self._max_age_sec:
            return latest.text
        return ""

    def _start_utterance(self):
        self._current_utterance = _TTSUtterance("", time.monotonic())
        self._utterances.append(self._current_utterance)

    def _append_utterance(self, text):
        if text.strip():
            self._utterances.append(_TTSUtterance(text, time.monotonic()))

    def _has_echo_length(self, text):
        han_count = len(re.findall(r"[\u3400-\u9fff]", text))
        if han_count:
            return han_count >= self._echo_min_han_chars
        return len(_text_tokens(text)) >= self._echo_min_latin_words


class BargeInGate(FrameProcessor):
    def __init__(
        self,
        *,
        settings: BargeInGateSettings,
        acoustic: AcousticEvidenceProcessor | None = None,
        tts_reference: TTSTextReferenceProcessor | None = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._settings = settings
        self._acoustic = acoustic if settings.acoustic_enabled else None
        self._tts_reference = tts_reference
        self._bot_speaking = False
        self._vad_generation = 0
        self._candidates = OrderedDict()
        self._current_candidate_key = None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self._vad_generation += 1
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, VADUserStoppedSpeakingFrame):
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, (EndFrame, CancelFrame)):
            self._candidates.clear()
            self._current_candidate_key = None
            self._bot_speaking = False
            await self.push_frame(frame, direction)
            return
        if not isinstance(frame, (InterimTranscriptionFrame, TranscriptionFrame)):
            await self.push_frame(frame, direction)
            return
        if self._settings.mode == "off" or not frame.text.strip():
            await self.push_frame(frame, direction)
            return

        is_final = isinstance(frame, TranscriptionFrame)
        candidate = self._candidate_for(frame.text, is_final)
        candidate.final_seen = candidate.final_seen or is_final
        if not is_final:
            candidate.interim_text = _normalize_text(frame.text)

        if candidate.status == "pending":
            self._evaluate_candidate(candidate, frame.text, is_final)
        self._log_decision(candidate, frame.text, is_final)

        blocked = candidate.status in {"pending", "dropped"}
        if self._settings.mode == "enforce" and blocked:
            return
        if is_final and candidate.status == "approved" and not self._bot_speaking and self._acoustic:
            self._acoustic.commit_baseline(candidate.segment_id)
        await self.push_frame(frame, direction)

    def _candidate_for(self, text: str, is_final: bool):
        latest_key = self._segment_id()
        current = self._candidates.get(self._current_candidate_key)
        if is_final:
            matched = self._match_final_candidate(text)
            if matched is not None:
                return matched
        if current is not None and not current.final_seen:
            if is_final or current.segment_id == latest_key:
                return current

        existing = self._candidates.get(latest_key)
        if existing is not None and (is_final or not existing.final_seen):
            self._current_candidate_key = latest_key
            return existing

        candidate = _Candidate(latest_key, time.monotonic())
        if not self._bot_speaking:
            self._approve(candidate, "listening_passed")
        self._candidates[latest_key] = candidate
        self._current_candidate_key = latest_key
        self._prune_candidates()
        return candidate

    def _match_final_candidate(self, text: str):
        final_text = _normalize_text(text)
        best_key = None
        best_candidate = None
        best_score = 0.0
        for key, candidate in reversed(self._candidates.items()):
            if candidate.final_seen or not candidate.interim_text:
                continue
            score = _text_continuity(final_text, candidate.interim_text)
            if score >= 0.5 and score > best_score:
                best_key = key
                best_candidate = candidate
                best_score = score
        if best_candidate is not None:
            self._current_candidate_key = best_key
        return best_candidate

    def _evaluate_candidate(self, candidate: _Candidate, text: str, is_final: bool):
        if self._tts_reference:
            echo = self._tts_reference.match(text)
            candidate.echo_score = echo.score
            if echo.confirmed:
                candidate.status = "dropped"
                candidate.reason = f"echo_confirmed:{echo.score:.3f}"
                return
            if not is_final and echo.score >= self._settings.echo_min_score:
                candidate.status = "pending"
                candidate.reason = f"echo_suspected:{echo.score:.3f}"
                return

        if self._acoustic:
            acoustic = self._acoustic.evaluate(candidate.segment_id)
            candidate.reason = acoustic.reason
            if not acoustic.allowed:
                candidate.status = "dropped" if is_final else "pending"
                return

        if is_final:
            self._approve(candidate, "final_passed")
            return

        normalized = _normalize_text(text)
        if not self._has_interim_length(normalized):
            candidate.status = "pending"
            candidate.reason = "interim_too_short"
            candidate.stable_text = ""
            candidate.stable_since = None
            return

        now = time.monotonic()
        if not candidate.stable_text or not normalized.startswith(candidate.stable_text):
            candidate.stable_text = normalized
            candidate.stable_since = now
        stable_ms = (now - candidate.stable_since) * 1000
        if stable_ms >= self._settings.interim_stable_ms:
            self._approve(candidate, "interim_stable")
        else:
            candidate.status = "pending"
            candidate.reason = f"interim_stabilizing:{stable_ms:.0f}ms"

    def _approve(self, candidate: _Candidate, reason: str):
        candidate.status = "approved"
        candidate.reason = reason

    def _segment_id(self):
        if self._acoustic:
            segment_id = self._acoustic.latest_segment_id
            if segment_id is not None:
                return segment_id
        return ("vad", self._vad_generation)

    def _has_interim_length(self, text):
        han_count = len(re.findall(r"[\u3400-\u9fff]", text))
        if han_count:
            return han_count >= self._settings.min_han_chars
        return len(_text_tokens(text)) >= self._settings.min_latin_words

    def _prune_candidates(self):
        cutoff = time.monotonic() - 15.0
        expired = [
            key for key, candidate in self._candidates.items()
            if candidate.created_at < cutoff and candidate.final_seen
        ]
        for key in expired:
            self._candidates.pop(key, None)
        while len(self._candidates) > 16:
            self._candidates.popitem(last=False)

    def _log_decision(self, candidate: _Candidate, text: str, is_final: bool):
        acoustic = (
            self._acoustic.evaluate(candidate.segment_id) if self._acoustic else None
        )
        _logger.info(
            "standard_barge_in_decision mode=%s segment=%s status=%s reason=%s "
            "final=%s text_chars=%d echo_score=%s speech_dbfs=%s noise_dbfs=%s "
            "baseline_dbfs=%s active_ms=%s",
            self._settings.mode,
            candidate.segment_id,
            candidate.status,
            candidate.reason,
            is_final,
            len(text.strip()),
            _rounded(candidate.echo_score),
            _rounded(acoustic.speech_dbfs if acoustic else None),
            _rounded(acoustic.noise_dbfs if acoustic else None),
            _rounded(acoustic.baseline_dbfs if acoustic else None),
            acoustic.active_ms if acoustic else None,
        )


def _normalize_text(text):
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    return " ".join(_text_tokens(normalized))


def _text_tokens(text):
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    return re.findall(r"[\u3400-\u9fff]|[^\W_]+", normalized, flags=re.UNICODE)


def _text_continuity(final_text: str, interim_text: str):
    if not final_text or not interim_text:
        return 0.0
    if final_text.startswith(interim_text) or interim_text.startswith(final_text):
        return min(len(final_text), len(interim_text)) / max(len(final_text), len(interim_text))
    return 0.0


def _contains_han(text):
    return re.search(r"[\u3400-\u9fff]", text or "") is not None


def _ngrams(tokens, size):
    effective_size = min(size, len(tokens))
    return [tuple(tokens[index:index + effective_size]) for index in range(len(tokens) - effective_size + 1)]


def _rounded(value):
    return round(value, 2) if value is not None else None


def _env_bool(name, default):
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def _env_int(name, default):
    value = os.getenv(name)
    return int(value) if value is not None else default


def _env_float(name, default):
    value = os.getenv(name)
    return float(value) if value is not None else default
