import asyncio
import os
import tempfile
import time
import unittest
import wave
from pathlib import Path

from dotenv import load_dotenv
from pipecat.clocks.system_clock import SystemClock
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    EndFrame,
    InputAudioRawFrame,
    StartFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    TTSStoppedFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessorSetup
from pipecat.services.cartesia.stt import CartesiaLiveOptions, CartesiaSTTService
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.utils.asyncio.task_manager import TaskManager, TaskManagerParams

from collection_agents.processors.standard.barge_in import (
    BargeInGate,
    BargeInGateSettings,
    TTSTextReferenceProcessor,
)
from collection_agents.services.audio_assets import (
    DEFAULT_CARTESIA_VOICE_ID,
    DEFAULT_MODEL,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)

RUN_INTEGRATION = os.getenv("RUN_CARTESIA_INTEGRATION", "").strip() == "1"
CARTESIA_API_KEY = os.getenv("CARTESIA_API_KEY", "").strip()
INTEGRATION_READY = bool(RUN_INTEGRATION and CARTESIA_API_KEY)

ECHO_TEXT = "Hola. En este momento no puedo atender el teléfono."


class RecordingCartesiaTTSService(CartesiaTTSService):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.audio = bytearray()
        self.audio_complete = asyncio.Event()

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        if isinstance(frame, TTSAudioRawFrame):
            self.audio.extend(frame.audio)
        elif isinstance(frame, TTSStoppedFrame):
            self.audio_complete.set()


class ForwardingTTSTextReferenceProcessor(TTSTextReferenceProcessor):
    def __init__(self, downstream, **kwargs):
        super().__init__(**kwargs)
        self._downstream = downstream

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        await self._downstream.process_frame(frame, direction)


class RecordingCartesiaSTTService(CartesiaSTTService):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.final_transcripts = []

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        if isinstance(frame, TranscriptionFrame) and frame.text.strip():
            self.final_transcripts.append(frame.text.strip())

    async def wait_for_final(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.final_transcripts:
                return self.final_transcripts[-1]
            await asyncio.sleep(0.02)
        return None


class RecordingBargeInGate(BargeInGate):
    def __init__(self, *args, **kwargs):
        self.pushed = []
        super().__init__(*args, **kwargs)

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        self.pushed.append((frame, direction))


@unittest.skipUnless(
    INTEGRATION_READY,
    "Set RUN_CARTESIA_INTEGRATION=1 and CARTESIA_API_KEY to run this test.",
)
class CartesiaBargeInGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_cartesia_speech_transcribed_as_echo_does_not_enter_dialogue(self):
        reference, pcm = await self._synthesize()
        self.addAsyncCleanup(reference.cleanup)
        output_path = Path(
            os.getenv(
                "CARTESIA_TEST_AUDIO_PATH",
                str(Path(tempfile.gettempdir()) / "cartesia-barge-in-echo.wav"),
            )
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(output_path), "wb") as audio_file:
            audio_file.setframerate(8000)
            audio_file.setnchannels(1)
            audio_file.setsampwidth(2)
            audio_file.writeframes(pcm)

        transcript = await self._transcribe(pcm)
        self.assertIsNotNone(transcript, "Cartesia TTS audio produced no Cartesia STT final transcript")

        gate = RecordingBargeInGate(
            settings=BargeInGateSettings(mode="enforce", acoustic_enabled=False),
            tts_reference=reference,
        )
        task_manager = TaskManager()
        task_manager.setup(TaskManagerParams(loop=asyncio.get_running_loop()))
        clock = SystemClock()
        clock.start()
        await gate.setup(FrameProcessorSetup(clock=clock, task_manager=task_manager))
        self.addAsyncCleanup(gate.cleanup)
        await gate.process_frame(StartFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(
            TranscriptionFrame(transcript, "user", "2026-01-01T00:00:00Z"),
            FrameDirection.DOWNSTREAM,
        )

        forwarded = [frame for frame, _ in gate.pushed if isinstance(frame, TranscriptionFrame)]
        candidate = next(iter(gate._candidates.values()))
        self.assertEqual(forwarded, [])
        self.assertEqual(candidate.status, "dropped")
        self.assertTrue(candidate.reason.startswith("echo_confirmed"))
        print(f"\nCartesia audio: {output_path}")
        print(f"Cartesia STT transcript: {transcript}")
        print(f"Echo score: {candidate.echo_score:.3f}; decision: {candidate.reason}")

    @staticmethod
    async def _synthesize():
        tts = RecordingCartesiaTTSService(
            api_key=CARTESIA_API_KEY,
            voice_id=DEFAULT_CARTESIA_VOICE_ID,
            model=DEFAULT_MODEL,
            sample_rate=8000,
            params=CartesiaTTSService.InputParams(language="es"),
        )
        reference = ForwardingTTSTextReferenceProcessor(tts)
        task_manager = TaskManager()
        task_manager.setup(TaskManagerParams(loop=asyncio.get_running_loop()))
        clock = SystemClock()
        clock.start()
        setup = FrameProcessorSetup(clock=clock, task_manager=task_manager)
        await reference.setup(setup)
        await tts.setup(setup)
        try:
            await reference.process_frame(StartFrame(), FrameDirection.DOWNSTREAM)
            await reference.process_frame(TTSSpeakFrame(ECHO_TEXT), FrameDirection.DOWNSTREAM)
            await asyncio.wait_for(tts.audio_complete.wait(), timeout=30)
            await reference.process_frame(BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        finally:
            await tts.stop(EndFrame())
            await tts.cleanup()
        if not tts.audio:
            raise AssertionError("Cartesia TTS returned no audio")
        return reference, bytes(tts.audio)

    @staticmethod
    async def _transcribe(pcm: bytes) -> str | None:
        stt = RecordingCartesiaSTTService(
            api_key=CARTESIA_API_KEY,
            sample_rate=8000,
            live_options=CartesiaLiveOptions(
                model="ink-whisper",
                language="es",
                encoding="pcm_s16le",
                sample_rate=8000,
            ),
        )
        task_manager = TaskManager()
        task_manager.setup(TaskManagerParams(loop=asyncio.get_running_loop()))
        clock = SystemClock()
        clock.start()
        await stt.setup(FrameProcessorSetup(clock=clock, task_manager=task_manager))
        try:
            await stt.process_frame(StartFrame(enable_metrics=True), FrameDirection.DOWNSTREAM)
            await stt.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            chunk_size = 8000 * 2 * 20 // 1000
            for offset in range(0, len(pcm), chunk_size):
                await stt.process_frame(
                    InputAudioRawFrame(
                        audio=pcm[offset:offset + chunk_size],
                        sample_rate=8000,
                        num_channels=1,
                    ),
                    FrameDirection.DOWNSTREAM,
                )
            await stt.process_frame(
                VADUserStoppedSpeakingFrame(stop_secs=0.5),
                FrameDirection.DOWNSTREAM,
            )
            return await stt.wait_for_final()
        finally:
            await stt.stop(EndFrame())
            await stt.cleanup()


if __name__ == "__main__":
    unittest.main()
