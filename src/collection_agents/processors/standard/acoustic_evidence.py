import logging
import math
import time
from array import array
from collections import OrderedDict, deque
from dataclasses import dataclass, field

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

_logger = logging.getLogger(__name__)

_FULL_SCALE = 32768.0
_SILENCE_DBFS = -96.0


@dataclass
class AcousticDecision:
    allowed: bool
    reason: str
    segment_id: int | None
    speech_dbfs: float | None = None
    noise_dbfs: float | None = None
    baseline_dbfs: float | None = None
    active_ms: int = 0


@dataclass
class _AudioWindow:
    rms_dbfs: float


@dataclass
class _SpeechSegment:
    segment_id: int
    started_at: float
    windows: deque = field(default_factory=deque)
    stopped_at: float | None = None


class AcousticEvidenceProcessor(FrameProcessor):
    def __init__(
        self,
        *,
        sample_rate: int = 8000,
        window_ms: int = 32,
        noise_margin_db: float = 10.0,
        baseline_max_drop_db: float = 12.0,
        min_active_ms: int = 64,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._sample_rate = sample_rate
        self._window_samples = int(sample_rate * window_ms / 1000)
        self._window_ms = window_ms
        self._noise_margin_db = noise_margin_db
        self._baseline_max_drop_db = baseline_max_drop_db
        self._min_active_ms = min_active_ms
        self._carry = bytearray()
        self._recent_windows = deque(maxlen=max(1, int(500 / window_ms)))
        self._noise_windows = deque(maxlen=max(1, int(5000 / window_ms)))
        self._segments = OrderedDict()
        self._current_segment = None
        self._next_segment_id = 1
        self._bot_speaking = False
        self._baseline_samples = deque(maxlen=8)

    @property
    def latest_segment_id(self):
        if self._current_segment is not None:
            return self._current_segment.segment_id
        return next(reversed(self._segments), None)

    @property
    def baseline_dbfs(self):
        if len(self._baseline_samples) < 2:
            return None
        ordered = sorted(self._baseline_samples)
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[middle]
        return (ordered[middle - 1] + ordered[middle]) / 2

    @property
    def noise_dbfs(self):
        if not self._noise_windows:
            return -60.0
        ordered = sorted(self._noise_windows)
        index = max(0, int((len(ordered) - 1) * 0.2))
        return ordered[index]

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, InputAudioRawFrame):
            self._observe_audio(frame)
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            self._start_segment()
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._stop_current_segment()
        elif isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
        elif isinstance(frame, (EndFrame, CancelFrame)):
            self.clear()

        await self.push_frame(frame, direction)

    def evaluate(self, segment_id) -> AcousticDecision:
        segment = self._segments.get(segment_id)
        if segment is None:
            return AcousticDecision(False, "no_audio_segment", segment_id)

        speech_dbfs = self._speech_dbfs(segment)
        if speech_dbfs is None:
            return AcousticDecision(False, "no_audio_energy", segment_id)

        noise_dbfs = self.noise_dbfs
        active_threshold = max(noise_dbfs + 6.0, -55.0)
        active_windows = sum(
            1 for window in segment.windows if window.rms_dbfs >= active_threshold
        )
        active_ms = active_windows * self._window_ms
        baseline_dbfs = self.baseline_dbfs
        details = {
            "segment_id": segment_id,
            "speech_dbfs": speech_dbfs,
            "noise_dbfs": noise_dbfs,
            "baseline_dbfs": baseline_dbfs,
            "active_ms": active_ms,
        }
        if speech_dbfs < -50.0:
            return AcousticDecision(False, "below_absolute_floor", **details)
        if active_ms < self._min_active_ms:
            return AcousticDecision(False, "insufficient_active_audio", **details)
        if speech_dbfs < noise_dbfs + self._noise_margin_db:
            return AcousticDecision(False, "below_noise_margin", **details)
        if (
            baseline_dbfs is not None
            and speech_dbfs < baseline_dbfs - self._baseline_max_drop_db
        ):
            return AcousticDecision(False, "below_speaker_baseline", **details)
        return AcousticDecision(True, "acoustic_passed", **details)

    def commit_baseline(self, segment_id):
        segment = self._segments.get(segment_id)
        if segment is None:
            return
        speech_dbfs = self._speech_dbfs(segment)
        if speech_dbfs is None or speech_dbfs < self.noise_dbfs + 6.0:
            return
        self._baseline_samples.append(speech_dbfs)

    def clear(self):
        self._carry.clear()
        self._recent_windows.clear()
        self._noise_windows.clear()
        self._segments.clear()
        self._current_segment = None
        self._baseline_samples.clear()
        self._bot_speaking = False

    def _observe_audio(self, frame: InputAudioRawFrame):
        if frame.num_channels != 1 or (frame.sample_rate or self._sample_rate) != self._sample_rate:
            return
        self._carry.extend(frame.audio)
        window_bytes = self._window_samples * 2
        while len(self._carry) >= window_bytes:
            pcm = bytes(self._carry[:window_bytes])
            del self._carry[:window_bytes]
            window = self._make_window(pcm)
            if self._current_segment is not None:
                self._current_segment.windows.append(window)
            else:
                self._recent_windows.append(window)
                if not self._bot_speaking:
                    self._noise_windows.append(window.rms_dbfs)
        self._prune_segments()

    def _make_window(self, pcm: bytes):
        samples = array("h")
        samples.frombytes(pcm)
        mean_square = sum(sample * sample for sample in samples) / len(samples)
        rms_dbfs = 20 * math.log10(max(math.sqrt(mean_square), 1.0) / _FULL_SCALE)
        return _AudioWindow(rms_dbfs)

    def _start_segment(self):
        self._stop_current_segment()
        segment = _SpeechSegment(self._next_segment_id, time.monotonic())
        self._next_segment_id += 1
        segment.windows = deque(
            self._recent_windows,
            maxlen=max(1, int(20000 / self._window_ms)),
        )
        self._segments[segment.segment_id] = segment
        self._current_segment = segment

    def _stop_current_segment(self):
        if self._current_segment is None:
            return
        self._current_segment.stopped_at = time.monotonic()
        self._current_segment = None

    def _speech_dbfs(self, segment: _SpeechSegment):
        if not segment.windows:
            return None
        ordered = sorted(window.rms_dbfs for window in segment.windows)
        index = int((len(ordered) - 1) * 0.75)
        speech_dbfs = ordered[index]
        return speech_dbfs if speech_dbfs > _SILENCE_DBFS else None

    def _prune_segments(self):
        while len(self._segments) > 16:
            oldest_id = next(iter(self._segments))
            if self._current_segment and oldest_id == self._current_segment.segment_id:
                break
            self._segments.pop(oldest_id)
