import unittest
from array import array

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    EndFrame,
    InputAudioRawFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from collection_agents.processors.standard.acoustic_evidence import AcousticEvidenceProcessor
from collection_agents.processors.standard.barge_in import BargeInGate, BargeInGateSettings


class RecordingAcousticEvidence(AcousticEvidenceProcessor):
    def __init__(self, *args, **kwargs):
        self.pushed = []
        super().__init__(*args, **kwargs)

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        self.pushed.append((frame, direction))


class RecordingBargeInGate(BargeInGate):
    def __init__(self, *args, **kwargs):
        self.pushed = []
        super().__init__(*args, **kwargs)

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        self.pushed.append((frame, direction))


def _pcm(amplitude, duration_ms=320):
    sample_count = 8000 * duration_ms // 1000
    return array("h", [amplitude] * sample_count).tobytes()


def _audio(amplitude, duration_ms=320):
    return InputAudioRawFrame(
        audio=_pcm(amplitude, duration_ms),
        sample_rate=8000,
        num_channels=1,
    )


def _final(text="help me"):
    return TranscriptionFrame(text, "user", "2026-01-01T00:00:00Z")


class AcousticEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_loud_segment_passes_above_dynamic_noise(self):
        acoustic = RecordingAcousticEvidence()
        await acoustic.process_frame(_audio(20, 1000), FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(_audio(3000), FrameDirection.DOWNSTREAM)

        decision = acoustic.evaluate(acoustic.latest_segment_id)

        self.assertTrue(decision.allowed, decision)
        self.assertGreaterEqual(decision.active_ms, 64)
        self.assertGreater(decision.speech_dbfs, decision.noise_dbfs + 10)

    async def test_low_energy_segment_is_rejected(self):
        acoustic = RecordingAcousticEvidence()
        await acoustic.process_frame(_audio(20, 1000), FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(_audio(30), FrameDirection.DOWNSTREAM)

        decision = acoustic.evaluate(acoustic.latest_segment_id)

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "below_absolute_floor")

    async def test_baseline_requires_two_samples_and_rejects_large_drop(self):
        acoustic = RecordingAcousticEvidence()
        await acoustic.process_frame(_audio(20, 1000), FrameDirection.DOWNSTREAM)
        for _ in range(2):
            await acoustic.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            await acoustic.process_frame(_audio(3000), FrameDirection.DOWNSTREAM)
            acoustic.commit_baseline(acoustic.latest_segment_id)
            await acoustic.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        self.assertIsNotNone(acoustic.baseline_dbfs)

        await acoustic.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(_audio(300), FrameDirection.DOWNSTREAM)
        decision = acoustic.evaluate(acoustic.latest_segment_id)

        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "below_speaker_baseline")

    async def test_gate_uses_acoustic_rejection_for_final(self):
        acoustic = RecordingAcousticEvidence()
        gate = RecordingBargeInGate(
            settings=BargeInGateSettings(mode="enforce"),
            acoustic=acoustic,
        )
        await gate.process_frame(BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(_audio(20, 1000), FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(_audio(30), FrameDirection.DOWNSTREAM)

        await gate.process_frame(_final(), FrameDirection.DOWNSTREAM)

        self.assertFalse(any(isinstance(frame, TranscriptionFrame) for frame, _ in gate.pushed))

    async def test_gate_allows_loud_segment_and_normal_finals_build_baseline(self):
        acoustic = RecordingAcousticEvidence()
        gate = RecordingBargeInGate(
            settings=BargeInGateSettings(mode="enforce"),
            acoustic=acoustic,
        )
        await acoustic.process_frame(_audio(20, 1000), FrameDirection.DOWNSTREAM)
        await gate.process_frame(BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(_audio(3000), FrameDirection.DOWNSTREAM)

        await gate.process_frame(_final(), FrameDirection.DOWNSTREAM)

        self.assertTrue(any(isinstance(frame, TranscriptionFrame) for frame, _ in gate.pushed))

        await gate.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        for _ in range(2):
            await acoustic.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            await acoustic.process_frame(_audio(3000), FrameDirection.DOWNSTREAM)
            await gate.process_frame(_final(), FrameDirection.DOWNSTREAM)
            await acoustic.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        self.assertIsNotNone(acoustic.baseline_dbfs)

    async def test_audio_and_vad_frames_are_forwarded_and_cleanup_is_bounded(self):
        acoustic = RecordingAcousticEvidence()
        audio = _audio(3000)
        started = VADUserStartedSpeakingFrame()

        ended = EndFrame()
        await acoustic.process_frame(started, FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(audio, FrameDirection.DOWNSTREAM)
        await acoustic.process_frame(ended, FrameDirection.DOWNSTREAM)

        self.assertEqual([frame for frame, _ in acoustic.pushed], [started, audio, ended])
        self.assertIsNone(acoustic.latest_segment_id)
        self.assertEqual(len(acoustic._segments), 0)


if __name__ == "__main__":
    unittest.main()
