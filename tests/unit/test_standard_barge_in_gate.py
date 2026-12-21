import asyncio
import unittest

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InterimTranscriptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMTextFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    VADUserStartedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from collection_agents.processors.standard.barge_in import (
    BargeInGate,
    BargeInGateSettings,
    TTSTextReferenceProcessor,
)


class RecordingBargeInGate(BargeInGate):
    def __init__(self, *args, **kwargs):
        self.pushed = []
        super().__init__(*args, **kwargs)

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        self.pushed.append((frame, direction))


def _settings(mode="enforce"):
    return BargeInGateSettings(mode=mode, acoustic_enabled=False)


def _interim(text):
    return InterimTranscriptionFrame(text, "user", "2026-01-01T00:00:00Z")


def _final(text):
    return TranscriptionFrame(text, "user", "2026-01-01T00:00:00Z")


def _transcripts(gate):
    return [
        frame for frame, _ in gate.pushed
        if isinstance(frame, (InterimTranscriptionFrame, TranscriptionFrame))
    ]


class BargeInGateTests(unittest.IsolatedAsyncioTestCase):
    async def _bot_speaking(self, gate):
        await gate.process_frame(BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)

    async def test_long_matching_final_is_confirmed_echo(self):
        reference = TTSTextReferenceProcessor()
        text = "Hola. En este momento no puedo atender el teléfono."
        await reference.process_frame(TTSSpeakFrame(text), FrameDirection.DOWNSTREAM)
        gate = RecordingBargeInGate(settings=_settings(), tts_reference=reference)
        await self._bot_speaking(gate)

        await gate.process_frame(_final(text), FrameDirection.DOWNSTREAM)

        self.assertEqual(_transcripts(gate), [])
        candidate = next(iter(gate._candidates.values()))
        self.assertEqual(candidate.status, "dropped")
        self.assertTrue(candidate.reason.startswith("echo_confirmed"))

    async def test_short_shared_answer_is_not_echo(self):
        reference = TTSTextReferenceProcessor()
        await reference.process_frame(
            TTSSpeakFrame("好的，请问您现在方便处理这笔账单吗？"),
            FrameDirection.DOWNSTREAM,
        )
        gate = RecordingBargeInGate(settings=_settings(), tts_reference=reference)
        await self._bot_speaking(gate)

        await gate.process_frame(_final("好的"), FrameDirection.DOWNSTREAM)

        self.assertEqual([frame.text for frame in _transcripts(gate)], ["好的"])

    async def test_interim_requires_stable_duration(self):
        gate = RecordingBargeInGate(settings=_settings())
        await self._bot_speaking(gate)

        await gate.process_frame(_interim("hello world"), FrameDirection.DOWNSTREAM)
        self.assertEqual(_transcripts(gate), [])
        await asyncio.sleep(0.08)
        await gate.process_frame(_interim("hello world"), FrameDirection.DOWNSTREAM)
        self.assertEqual(_transcripts(gate), [])
        await asyncio.sleep(0.08)
        await gate.process_frame(_interim("hello world"), FrameDirection.DOWNSTREAM)

        self.assertEqual([frame.text for frame in _transcripts(gate)], ["hello world"])

    async def test_final_single_character_command_can_interrupt(self):
        gate = RecordingBargeInGate(settings=_settings())
        await self._bot_speaking(gate)

        await gate.process_frame(_final("停"), FrameDirection.DOWNSTREAM)

        self.assertEqual([frame.text for frame in _transcripts(gate)], ["停"])

    async def test_listening_state_keeps_first_interim(self):
        gate = RecordingBargeInGate(settings=_settings())

        await gate.process_frame(_interim("hello"), FrameDirection.DOWNSTREAM)

        self.assertEqual([frame.text for frame in _transcripts(gate)], ["hello"])

    async def test_shadow_mode_observes_without_blocking(self):
        gate = RecordingBargeInGate(settings=_settings("shadow"))
        await self._bot_speaking(gate)

        await gate.process_frame(_interim("hello"), FrameDirection.DOWNSTREAM)

        self.assertEqual([frame.text for frame in _transcripts(gate)], ["hello"])
        candidate = next(iter(gate._candidates.values()))
        self.assertEqual(candidate.status, "pending")

    async def test_late_final_inherits_echo_rejection_after_bot_stops(self):
        reference = TTSTextReferenceProcessor()
        text = "Please listen to this complete automated message."
        await reference.process_frame(TTSSpeakFrame(text), FrameDirection.DOWNSTREAM)
        gate = RecordingBargeInGate(settings=_settings(), tts_reference=reference)
        await self._bot_speaking(gate)
        await gate.process_frame(_interim(text), FrameDirection.DOWNSTREAM)
        await gate.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        await gate.process_frame(_final(text), FrameDirection.DOWNSTREAM)

        self.assertEqual(_transcripts(gate), [])

    async def test_new_vad_segment_can_be_approved_after_rejection(self):
        reference = TTSTextReferenceProcessor()
        text = "Please listen to this complete automated message."
        await reference.process_frame(TTSSpeakFrame(text), FrameDirection.DOWNSTREAM)
        gate = RecordingBargeInGate(settings=_settings(), tts_reference=reference)
        await self._bot_speaking(gate)
        await gate.process_frame(_final(text), FrameDirection.DOWNSTREAM)

        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(_final("I need help"), FrameDirection.DOWNSTREAM)

        self.assertEqual([frame.text for frame in _transcripts(gate)], ["I need help"])

    async def test_idle_interim_remains_approved_when_bot_starts(self):
        gate = RecordingBargeInGate(settings=_settings())
        await gate.process_frame(_interim("hello"), FrameDirection.DOWNSTREAM)
        await gate.process_frame(BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        await gate.process_frame(_final("hello"), FrameDirection.DOWNSTREAM)

        self.assertEqual(
            [frame.text for frame in _transcripts(gate)],
            ["hello", "hello"],
        )

    async def test_old_final_cannot_escape_through_new_vad_segment(self):
        reference = TTSTextReferenceProcessor()
        echo_text = "Please listen to this complete automated message."
        await reference.process_frame(TTSSpeakFrame(echo_text), FrameDirection.DOWNSTREAM)
        gate = RecordingBargeInGate(settings=_settings(), tts_reference=reference)
        await self._bot_speaking(gate)
        await gate.process_frame(_interim(echo_text), FrameDirection.DOWNSTREAM)
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        await gate.process_frame(_final(echo_text), FrameDirection.DOWNSTREAM)
        self.assertEqual(_transcripts(gate), [])

        await gate.process_frame(_interim("I need help"), FrameDirection.DOWNSTREAM)
        await gate.process_frame(_final("I need help"), FrameDirection.DOWNSTREAM)
        self.assertEqual([frame.text for frame in _transcripts(gate)], ["I need help"])

    async def test_short_echo_prefix_cannot_interrupt_before_it_grows(self):
        reference = TTSTextReferenceProcessor()
        text = "请现在不要挂断电话"
        await reference.process_frame(TTSSpeakFrame(text), FrameDirection.DOWNSTREAM)
        gate = RecordingBargeInGate(settings=_settings(), tts_reference=reference)
        await self._bot_speaking(gate)

        await gate.process_frame(_interim("请现"), FrameDirection.DOWNSTREAM)
        await asyncio.sleep(0.16)
        await gate.process_frame(_interim("请现"), FrameDirection.DOWNSTREAM)
        self.assertEqual(_transcripts(gate), [])
        self.assertEqual(
            next(iter(gate._candidates.values())).reason,
            "echo_suspected:1.000",
        )

        await gate.process_frame(_final(text), FrameDirection.DOWNSTREAM)
        self.assertEqual(_transcripts(gate), [])

    async def test_late_final_returns_to_matching_interim_candidate(self):
        reference = TTSTextReferenceProcessor()
        echo_text = "Please listen to this complete automated message."
        await reference.process_frame(TTSSpeakFrame(echo_text), FrameDirection.DOWNSTREAM)
        gate = RecordingBargeInGate(settings=_settings(), tts_reference=reference)
        await self._bot_speaking(gate)
        await gate.process_frame(_interim(echo_text), FrameDirection.DOWNSTREAM)
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(_interim("I need help"), FrameDirection.DOWNSTREAM)

        await gate.process_frame(_final(echo_text), FrameDirection.DOWNSTREAM)
        self.assertEqual(_transcripts(gate), [])
        current = gate._candidates[gate._current_candidate_key]
        self.assertEqual(current.status, "dropped")
        self.assertTrue(current.reason.startswith("echo_confirmed"))

        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(_final("I need help"), FrameDirection.DOWNSTREAM)
        self.assertEqual([frame.text for frame in _transcripts(gate)], ["I need help"])

    async def test_equal_text_final_prefers_latest_listening_candidate(self):
        reference = TTSTextReferenceProcessor()
        text = "Please listen to this complete automated message."
        await reference.process_frame(TTSSpeakFrame(text), FrameDirection.DOWNSTREAM)
        gate = RecordingBargeInGate(settings=_settings(), tts_reference=reference)
        await self._bot_speaking(gate)
        await gate.process_frame(_interim(text), FrameDirection.DOWNSTREAM)
        await gate.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(_interim(text), FrameDirection.DOWNSTREAM)

        await gate.process_frame(_final(text), FrameDirection.DOWNSTREAM)

        self.assertEqual([frame.text for frame in _transcripts(gate)], [text, text])
        current = gate._candidates[gate._current_candidate_key]
        self.assertEqual(current.reason, "listening_passed")

    async def test_continuous_speech_final_survives_multiple_vad_segments(self):
        gate = RecordingBargeInGate(settings=_settings())
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(_interim("I have"), FrameDirection.DOWNSTREAM)
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(_interim("I have no money"), FrameDirection.DOWNSTREAM)

        await gate.process_frame(
            _final("I have no money right now."),
            FrameDirection.DOWNSTREAM,
        )

        self.assertEqual(
            [frame.text for frame in _transcripts(gate)],
            ["I have", "I have no money", "I have no money right now."],
        )

    async def test_reference_contains_only_current_playback(self):
        reference = TTSTextReferenceProcessor()
        await reference.process_frame(TTSSpeakFrame("old assistant turn"), FrameDirection.DOWNSTREAM)
        await reference.process_frame(TTSSpeakFrame("current assistant turn"), FrameDirection.DOWNSTREAM)
        await reference.process_frame(BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        self.assertEqual(reference.reference_text(), "current assistant turn")

    async def test_fixed_message_segment_keeps_full_reference(self):
        reference = TTSTextReferenceProcessor()
        full_text = "Please leave a message. We will call you back."
        await reference.process_frame(
            LLMMessagesAppendFrame(
                messages=[{"role": "assistant", "content": full_text}],
                run_llm=False,
            ),
            FrameDirection.DOWNSTREAM,
        )
        await reference.process_frame(
            TTSSpeakFrame("Please leave a message."),
            FrameDirection.DOWNSTREAM,
        )

        self.assertEqual(reference.reference_text(), full_text)

    async def test_llm_chunks_form_one_echo_reference(self):
        reference = TTSTextReferenceProcessor()
        await reference.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
        await reference.process_frame(LLMTextFrame("Please listen "), FrameDirection.DOWNSTREAM)
        await reference.process_frame(LLMTextFrame("to this message"), FrameDirection.DOWNSTREAM)
        await reference.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

        match = reference.match("Please listen to this message")

        self.assertTrue(match.confirmed)
        self.assertEqual(match.score, 1.0)


if __name__ == "__main__":
    unittest.main()
