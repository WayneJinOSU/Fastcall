import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from deepgram import LiveOptions
from pipecat.frames.frames import InterimTranscriptionFrame, TranscriptionFrame
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.deepgram.stt import DeepgramSTTService

from collection_agents.services.providers import FastcallDeepgramSTTService


class DeepgramResultGateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = FastcallDeepgramSTTService(
            api_key="test-key",
            live_options=LiveOptions(
                encoding="linear16", language="en-US", model="nova-2", channels=1
            ),
        )
        self.push_mock = patch.object(
            DeepgramSTTService, "push_frame", new_callable=AsyncMock
        ).start()
        self.addCleanup(patch.stopall)

    def result(self, text, start, duration, is_final, speech_final, from_finalize=False):
        return SimpleNamespace(
            start=start,
            duration=duration,
            is_final=is_final,
            speech_final=speech_final,
            from_finalize=from_finalize,
            channel=SimpleNamespace(alternatives=[SimpleNamespace(
                transcript=text, words=[], languages=[]
            )]),
        )

    async def push(self, text, start, duration, is_final, speech_final, from_finalize=False):
        result = self.result(text, start, duration, is_final, speech_final, from_finalize)
        frame_type = TranscriptionFrame if is_final else InterimTranscriptionFrame
        frame = frame_type(text, "user", "2026-01-01T00:00:00Z", result=result)
        await self.service.push_frame(frame, FrameDirection.DOWNSTREAM)
        return frame

    def forwarded(self):
        return [call.args[0] for call in self.push_mock.await_args_list]

    async def test_speech_final_is_marked_finalized(self):
        frame = await self.push("hello", 0.0, 1.0, True, True)

        self.assertTrue(frame.finalized)
        self.assertEqual(self.forwarded(), [frame])

    async def test_same_window_duplicate_final_is_dropped(self):
        first = await self.push("hello", 0.0, 1.0, True, True)
        await self.push("hello", 0.0, 1.0, True, True)

        self.assertEqual(self.forwarded(), [first])

    async def test_finalize_echo_after_terminal_final_is_dropped(self):
        first = await self.push("same text", 5.6, 4.36, True, True)
        self.service.request_finalize()
        self.service.confirm_finalize()
        await self.push("same text", 9.96, 0.2158, True, True, True)

        self.assertEqual(self.forwarded(), [first])
        self.assertFalse(self.service._finalize_pending)
        self.assertFalse(self.service._finalize_requested)

    async def test_new_interim_reopens_same_text_for_a_new_turn(self):
        first = await self.push("yes", 0.0, 1.0, True, True)
        interim = await self.push("yes", 1.0, 0.5, False, False)
        second = await self.push("yes", 1.0, 1.0, True, True, True)

        self.assertEqual(self.forwarded(), [first, interim, second])

    async def test_interim_covered_by_final_is_dropped(self):
        final = await self.push("hello world", 2.0, 1.5, True, True)
        await self.push("hello", 2.0, 1.0, False, False)

        self.assertEqual(self.forwarded(), [final])

    async def test_interim_starting_at_previous_final_end_is_allowed(self):
        final = await self.push("first", 2.0, 1.0, True, True)
        interim = await self.push("second", 3.0, 0.5, False, False)

        self.assertEqual(self.forwarded(), [final, interim])

    async def test_finalize_with_new_text_is_not_treated_as_echo(self):
        first = await self.push("old", 0.0, 1.0, True, True)
        correction = await self.push("new tail", 1.0, 0.5, True, True, True)

        self.assertEqual(self.forwarded(), [first, correction])


if __name__ == "__main__":
    unittest.main()
