import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from pipecat.clocks.system_clock import SystemClock
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    EndFrame,
    Frame,
    LLMFullResponseEndFrame,
    LLMTextFrame,
    TextFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    TTSTextFrame,
)
from pipecat.pipeline.base_task import PipelineTaskParams
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.task import PipelineTask
from pipecat.processors.frame_processor import FrameDirection, FrameProcessorSetup
from pipecat.utils.asyncio.task_manager import TaskManager, TaskManagerParams

from collection_agents.events import (
    VoicemailDetectedEvent,
    VoicemailDetectedFrame,
)
from collection_agents.processors.common.hangup import GracefulHangupController, HangupState
from collection_agents.processors.common.hangup_phrase_detector import HangupPhraseDetector
from collection_agents.processors.common.voicemail_detector import VoicemailDetector


class RecordingPushMixin:
    def __init__(self, *args, **kwargs):
        self.pushed = []
        super().__init__(*args, **kwargs)

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        self.pushed.append((frame, direction))


class RecordingVoicemailDetector(RecordingPushMixin, VoicemailDetector):
    pass


class RecordingHangupPhraseDetector(RecordingPushMixin, HangupPhraseDetector):
    pass


def transcription(text, *, result=None):
    return TranscriptionFrame(
        text=text,
        user_id="user",
        timestamp="2026-01-01T00:00:00Z",
        result=result,
    )


class VoicemailDetectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_standard_emits_detection_event(self):
        detector = RecordingVoicemailDetector()

        await detector.process_frame(
            TextFrame("Please leave a message after the tone"),
            FrameDirection.DOWNSTREAM,
        )

        self.assertEqual(len(detector.pushed), 1)
        frame, _ = detector.pushed[0]
        self.assertIsInstance(frame, VoicemailDetectedFrame)
        self.assertIn("leave a message", frame.event.transcript_text)
        self.assertIn("leave a message", frame.event.matched_text)
        self.assertEqual(frame.event.source, "standard")
        self.assertIn("leave a message", frame.event.trigger_text)
        self.assertFalse(hasattr(frame.event, "prompt"))

    async def test_realtime_only_detects_upstream_and_emits_event(self):
        events = []
        detector = RecordingVoicemailDetector(
            mode="realtime",
            on_detected=events.append,
        )
        downstream = transcription("Please leave a message")

        await detector.process_frame(downstream, FrameDirection.DOWNSTREAM)
        self.assertEqual(events, [])
        self.assertEqual(detector.pushed, [(downstream, FrameDirection.DOWNSTREAM)])

        detector.pushed.clear()
        await detector.process_frame(BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await detector.process_frame(
            transcription(
                "Please leave a message after the tone",
                result=SimpleNamespace(item_id="item-123"),
            ),
            FrameDirection.UPSTREAM,
        )

        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], VoicemailDetectedEvent)
        self.assertEqual(events[0].item_id, "item-123")
        self.assertEqual(events[0].source, "realtime")
        self.assertIn("leave a message", events[0].transcript_text)
        self.assertEqual(
            [type(frame) for frame, _ in detector.pushed],
            [BotStartedSpeakingFrame],
        )

    async def test_realtime_without_event_callback_emits_frame_only(self):
        detector = RecordingVoicemailDetector(
            mode="realtime",
        )

        await detector.process_frame(
            transcription("Please leave a message"),
            FrameDirection.UPSTREAM,
        )

        self.assertEqual(len(detector.pushed), 1)
        frame, direction = detector.pushed[0]
        self.assertEqual(direction, FrameDirection.UPSTREAM)
        self.assertIsInstance(frame, VoicemailDetectedFrame)
        self.assertEqual(frame.event.source, "realtime")


class HangupPhraseDetectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_standard_buffers_text_and_marks_hangup(self):
        state = HangupState()
        sanitizer = RecordingHangupPhraseDetector(None, None, None, state)

        await sanitizer.process_frame(TextFrame("Thank you. Goodbye"), FrameDirection.DOWNSTREAM)
        self.assertFalse(state.is_hanging_up)
        await sanitizer.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)

        self.assertTrue(state.is_hanging_up)
        self.assertTrue(state.final_phrase_detected)
        self.assertEqual(len(sanitizer.pushed), 2)

    async def test_realtime_ignores_duplicate_llm_text_view(self):
        state = HangupState()
        sanitizer = RecordingHangupPhraseDetector(None, None, None, state, mode="realtime")

        await sanitizer.process_frame(LLMTextFrame("Goodbye"), FrameDirection.DOWNSTREAM)
        await sanitizer.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
        self.assertFalse(state.is_hanging_up)
        self.assertEqual(sanitizer._buffer, "")

        await sanitizer.process_frame(
            TTSTextFrame("Goodbye", aggregated_by="sentence"),
            FrameDirection.DOWNSTREAM,
        )
        await sanitizer.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
        self.assertTrue(state.is_hanging_up)
        self.assertTrue(state.final_phrase_detected)
        self.assertEqual(sanitizer._buffer, "")

    async def test_overflow_policies_remain_mode_specific(self):
        standard = RecordingHangupPhraseDetector(None, None, None)
        realtime = RecordingHangupPhraseDetector(None, None, None, mode="realtime")
        text = "word " * 199 + "Goodbye"

        await standard.process_frame(TextFrame(text), FrameDirection.DOWNSTREAM)
        self.assertTrue(standard._is_hanging_up)
        self.assertEqual(standard._buffer, "")

        await realtime.process_frame(
            TTSTextFrame(text, aggregated_by="sentence"),
            FrameDirection.DOWNSTREAM,
        )
        self.assertFalse(realtime._is_hanging_up)
        self.assertEqual(realtime._buffer, text[-1000:])


class GracefulHangupControllerTests(unittest.IsolatedAsyncioTestCase):
    async def test_resumed_speaking_cancels_hangup_after_audio_underrun(self):
        state = HangupState()
        state.is_hanging_up = True
        state.final_phrase_detected = True
        hangup_calls = []
        end_calls = []

        class RecordingController(RecordingPushMixin, GracefulHangupController):
            pass

        controller = RecordingController(
            hangup_state=state,
            hangup_cb=lambda: hangup_calls.append(1),
            end_pipeline_cb=lambda: end_calls.append(1),
            post_bot_stop_delay=0.05,
            fallback_exit_delay=5.0,
            end_frame_delay=0.01,
        )
        task_manager = TaskManager()
        task_manager.setup(TaskManagerParams(loop=asyncio.get_running_loop()))
        clock = SystemClock()
        clock.start()
        await controller.setup(
            FrameProcessorSetup(clock=clock, task_manager=task_manager)
        )

        await controller.process_frame(
            BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM
        )
        self.assertIsNotNone(controller._bot_stop_task)

        await controller.process_frame(
            BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM
        )
        await asyncio.sleep(0.15)
        self.assertEqual(hangup_calls, [])

        await controller.process_frame(
            BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM
        )
        await asyncio.sleep(0.2)
        self.assertEqual(hangup_calls, [1])

    async def test_real_pipeline_ends_from_root_for_both_trigger_directions(self):
        for direction in (FrameDirection.UPSTREAM, FrameDirection.DOWNSTREAM):
            with self.subTest(direction=direction):
                state = HangupState()
                state.is_hanging_up = True
                state.final_phrase_detected = True
                task = None
                controller = GracefulHangupController(
                    hangup_state=state,
                    end_pipeline_cb=lambda: task.queue_frame(EndFrame()),
                    post_bot_stop_delay=0,
                    end_frame_delay=0,
                )
                task = PipelineTask(Pipeline([controller]))
                run_task = asyncio.create_task(task.run(PipelineTaskParams(
                    loop=asyncio.get_running_loop()
                )))
                await asyncio.sleep(0.01)
                await controller.process_frame(BotStoppedSpeakingFrame(), direction)
                await asyncio.wait_for(run_task, timeout=1)
                self.assertTrue(controller._is_ended)

    async def test_failed_root_end_callback_keeps_retry_state(self):
        controller = GracefulHangupController(
            hangup_state=HangupState(),
            end_pipeline_cb=Mock(side_effect=RuntimeError("queue unavailable")),
        )
        await controller._perform_hangup_sequence(
            initial_delay=0, reason="test"
        )
        self.assertFalse(controller._is_ended)

    async def test_bot_stop_wait_does_not_recreate_fallback(self):
        state = HangupState()
        state.is_hanging_up = True
        state.final_phrase_detected = True

        class RecordingController(RecordingPushMixin, GracefulHangupController):
            pass

        controller = RecordingController(
            hangup_state=state,
            end_pipeline_cb=lambda: None,
            post_bot_stop_delay=5.0,
            fallback_exit_delay=5.0,
        )
        task_manager = TaskManager()
        task_manager.setup(TaskManagerParams(loop=asyncio.get_running_loop()))
        clock = SystemClock()
        clock.start()
        await controller.setup(
            FrameProcessorSetup(clock=clock, task_manager=task_manager)
        )

        await controller.process_frame(
            BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM
        )
        await controller.process_frame(Frame(), FrameDirection.DOWNSTREAM)

        self.assertIsNotNone(controller._bot_stop_task)
        self.assertIsNone(controller._fallback_task)
        await asyncio.sleep(0)
        controller._bot_stop_task.cancel()
        await asyncio.gather(controller._bot_stop_task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
