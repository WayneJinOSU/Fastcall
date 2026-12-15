import asyncio
import json
import logging

from websockets.exceptions import ConnectionClosed


logger = logging.getLogger(__name__)


PCM_FRAME_BYTES = 320
PCM_FRAME_INTERVAL_SEC = 0.02
MAX_AUDIO_FRAMES = 25
SEND_CLOSE_GRACE_SEC = 1


class MediaBackpressureOverflow(RuntimeError):
    pass


class AgentReadyTimeout(RuntimeError):
    pass


def is_expected_media_disconnect(error):
    if isinstance(error, (ConnectionClosed, ConnectionError)):
        return True
    message = str(error).lower()
    return any(pattern in message for pattern in (
        "close message has been sent",
        "websocket.disconnect",
        "disconnected",
        "unexpected asgi message 'websocket.send'",
        "response already completed",
    ))


class PCMFrameReassembler:
    def __init__(self, frame_bytes=PCM_FRAME_BYTES):
        self.frame_bytes = frame_bytes
        self.buffer = bytearray()

    def feed(self, data):
        self.buffer.extend(data)
        frames = []
        while len(self.buffer) >= self.frame_bytes:
            frames.append(bytes(self.buffer[:self.frame_bytes]))
            del self.buffer[:self.frame_bytes]
        return frames


class MediaBridge:
    def __init__(
        self, freeswitch_ws, agent_ws, call_id, on_hangup=None, on_agent_event=None,
        ready_timeout_sec=30, backpressure_timeout_sec=5,
    ):
        self.freeswitch_ws = freeswitch_ws
        self.ready_timeout_sec = ready_timeout_sec
        self.backpressure_timeout_sec = backpressure_timeout_sec
        self.agent_ws = agent_ws
        self.call_id = call_id
        self.on_hangup = on_hangup
        self.on_agent_event = on_agent_event
        self.caller_frames = asyncio.Queue(maxsize=MAX_AUDIO_FRAMES)
        self.agent_frames = asyncio.Queue(maxsize=MAX_AUDIO_FRAMES)
        self.pre_ready_frames = []
        self.ready = asyncio.Event()
        self.dropped_caller_frames = 0
        self.dropped_agent_frames = 0
        self._agent_reassembler = PCMFrameReassembler()
        self.last_output_at = 0.0
        self._tasks = []
        self.finished = asyncio.Event()
        self.hangup_requested = False
        self._agent_completed = asyncio.Event()
        self._last_agent_audio_at = None
        self._last_output_started_at = None
        self._media_stats = {
            "agent_audio_messages": 0,
            "agent_audio_bytes": 0,
            "agent_audio_frames": 0,
            "max_agent_arrival_gap_ms": 0.0,
            "max_agent_queue_frames": 0,
            "max_agent_message_bytes": 0,
            "max_agent_message_ms": 0.0,
            "caller_audio_frames": 0,
            "max_caller_send_ms": 0.0,
            "output_audio_frames": 0,
            "max_output_gap_ms": 0.0,
            "max_output_send_ms": 0.0,
            "total_output_send_ms": 0.0,
        }

    async def mark_ready(self):
        if self.ready.is_set():
            return
        await self.agent_ws.send(json.dumps({
            "action": "answer", "data": {"callUUID": self.call_id}
        }))
        self.ready.set()
        for frame in self.pre_ready_frames:
            if self.caller_frames.full():
                self.caller_frames.get_nowait()
                self.dropped_caller_frames += 1
            self.caller_frames.put_nowait(frame)
        self.pre_ready_frames.clear()

    async def accept_caller_bytes(self, data, reassembler):
        for frame in reassembler.feed(data):
            if not self.ready.is_set():
                if len(self.pre_ready_frames) == MAX_AUDIO_FRAMES:
                    self.pre_ready_frames.pop(0)
                    self.dropped_caller_frames += 1
                self.pre_ready_frames.append(frame)
            else:
                if self.caller_frames.full():
                    self.caller_frames.get_nowait()
                    self.dropped_caller_frames += 1
                self.caller_frames.put_nowait(frame)

    async def accept_agent_bytes(self, data):
        loop = asyncio.get_running_loop()
        now = loop.time()
        self._media_stats["agent_audio_messages"] += 1
        self._media_stats["agent_audio_bytes"] += len(data)
        self._media_stats["max_agent_message_bytes"] = max(
            self._media_stats["max_agent_message_bytes"], len(data),
        )
        if self._last_agent_audio_at is not None:
            self._media_stats["max_agent_arrival_gap_ms"] = max(
                self._media_stats["max_agent_arrival_gap_ms"],
                (now - self._last_agent_audio_at) * 1000,
            )
        self._last_agent_audio_at = now
        frames = self._agent_reassembler.feed(data)
        self._media_stats["agent_audio_frames"] += len(frames)
        for frame in frames:
            if self.agent_frames.full():
                self.agent_frames.get_nowait()
                self.dropped_agent_frames += 1
            self.agent_frames.put_nowait(frame)
            self._media_stats["max_agent_queue_frames"] = max(
                self._media_stats["max_agent_queue_frames"], self.agent_frames.qsize(),
            )
        self._media_stats["max_agent_message_ms"] = max(
            self._media_stats["max_agent_message_ms"], (loop.time() - now) * 1000,
        )

    async def _freeswitch_receive(self):
        reassembler = PCMFrameReassembler()
        while True:
            message = await self.freeswitch_ws.receive()
            if message.get("type") == "websocket.disconnect":
                logger.info(
                    "FreeSWITCH media disconnected call_id=%s code=%s reason=%s",
                    self.call_id, message.get("code"), message.get("reason"),
                )
                break
            if message.get("bytes"):
                await self.accept_caller_bytes(message["bytes"], reassembler)

    async def _agent_receive(self):
        try:
            while True:
                data = await self.agent_ws.recv()
                if isinstance(data, bytes):
                    if not self.hangup_requested:
                        await self.accept_agent_bytes(data)
                    continue
                event = json.loads(data)
                logger.info(
                    "Agent media event received call_id=%s action=%s event=%s",
                    self.call_id, event.get("action"), event.get("event"),
                )
                if event.get("action") == "hangup" and self.on_hangup:
                    logger.info("Agent requested hangup call_id=%s", self.call_id)
                    self.hangup_requested = True
                    await self.on_hangup(event.get("data", {}).get("code", 480))
                    continue
                accepted = True
                if self.on_agent_event is not None:
                    accepted = await self.on_agent_event(event)
                if event.get("event") == "session.completed" and accepted is not False:
                    self.hangup_requested = True
                    self._agent_completed.set()
                    break
        except ConnectionClosed as error:
            close_code = error.rcvd.code if error.rcvd is not None else None
            sent_code = error.sent.code if error.sent is not None else None
            logger.info(
                "Agent media disconnected call_id=%s type=%s code=%s sent_code=%s hangup_requested=%s",
                self.call_id, type(error).__name__, close_code, sent_code,
                self.hangup_requested,
            )
            if not self.hangup_requested:
                raise

    async def _agent_send(self):
        loop = asyncio.get_running_loop()
        while True:
            frame = await self.caller_frames.get()
            send_started = loop.time()
            try:
                await self.agent_ws.send(frame)
                send_ms = (loop.time() - send_started) * 1000
                self._media_stats["caller_audio_frames"] += 1
                self._media_stats["max_caller_send_ms"] = max(
                    self._media_stats["max_caller_send_ms"], send_ms,
                )
                if send_ms > 500:
                    logger.warning(
                        "Slow Agent audio send call_id=%s elapsed_ms=%.1f queue=%d",
                        self.call_id, send_ms, self.caller_frames.qsize(),
                    )
            except ConnectionClosed as error:
                close_code = error.rcvd.code if error.rcvd is not None else None
                logger.info(
                    "Agent media send closed call_id=%s code=%s",
                    self.call_id, close_code,
                )
                raise

    async def _freeswitch_send(self):
        await self.freeswitch_ws.send_text(json.dumps({
            "type": "rawAudio", "data": {"sampleRate": 8000}
        }, separators=(",", ":")))
        loop = asyncio.get_running_loop()
        while True:
            frame = await self.agent_frames.get()
            send_started = loop.time()
            if self._last_output_started_at is not None:
                self._media_stats["max_output_gap_ms"] = max(
                    self._media_stats["max_output_gap_ms"],
                    (send_started - self._last_output_started_at) * 1000,
                )
            self._last_output_started_at = send_started
            try:
                await self.freeswitch_ws.send_bytes(frame)
                self.last_output_at = loop.time()
                send_ms = (self.last_output_at - send_started) * 1000
                self._media_stats["output_audio_frames"] += 1
                self._media_stats["max_output_send_ms"] = max(
                    self._media_stats["max_output_send_ms"], send_ms,
                )
                self._media_stats["total_output_send_ms"] += send_ms
                if send_ms > 500:
                    logger.warning(
                        "Slow FreeSWITCH audio send call_id=%s elapsed_ms=%.1f queue=%d",
                        self.call_id, send_ms, self.agent_frames.qsize(),
                    )
            except Exception as error:
                if self.hangup_requested:
                    break
                logger.info(
                    "FreeSWITCH media send closed call_id=%s error=%s",
                    self.call_id, type(error).__name__,
                )
                raise

    async def _timing_reporter(self):
        loop = asyncio.get_running_loop()
        previous_at = loop.time()
        previous = (0, 0, 0, 0.0)
        while True:
            await asyncio.sleep(1)
            now = loop.time()
            current = (
                self._media_stats["agent_audio_frames"],
                self._media_stats["output_audio_frames"],
                self.dropped_agent_frames,
                self._media_stats["total_output_send_ms"],
            )
            changed = current[:3] != previous[:3]
            if not changed and self.agent_frames.empty():
                previous_at = now
                previous = current
                continue
            elapsed = max(0.001, now - previous_at)
            received = current[0] - previous[0]
            output = current[1] - previous[1]
            send_total = current[3] - previous[3]
            logger.info(
                "Media pacing call_id=%s receive_x=%.2f output_x=%.2f queue=%d "
                "dropped_agent=%d output_send_avg_ms=%.1f",
                self.call_id, received * PCM_FRAME_INTERVAL_SEC / elapsed,
                output * PCM_FRAME_INTERVAL_SEC / elapsed, self.agent_frames.qsize(),
                current[2] - previous[2], send_total / output if output else 0,
            )
            previous_at = now
            previous = current

    async def _ready_watchdog(self):
        try:
            await asyncio.wait_for(self.ready.wait(), timeout=self.ready_timeout_sec)
        except asyncio.TimeoutError as error:
            raise AgentReadyTimeout("Agent session was not ready before the deadline") from error
        await self.finished.wait()

    async def _backpressure_watchdog(self):
        loop = asyncio.get_running_loop()
        last_progress = loop.time()
        while True:
            if not self.agent_frames.full():
                last_progress = loop.time()
            elif self.last_output_at > last_progress:
                last_progress = self.last_output_at
            if self.agent_frames.full() and (
                loop.time() - last_progress >= self.backpressure_timeout_sec
            ):
                raise MediaBackpressureOverflow("Agent audio output exceeded 500ms")
            await asyncio.sleep(0.01)

    async def run(self):
        self._tasks = [
            asyncio.create_task(self._ready_watchdog(), name="ready-watchdog"),
            asyncio.create_task(self._backpressure_watchdog(), name="backpressure-watchdog"),
            asyncio.create_task(self._timing_reporter(), name="timing-reporter"),
            asyncio.create_task(self._freeswitch_receive(), name="freeswitch-receive"),
            asyncio.create_task(self._agent_receive(), name="agent-receive"),
            asyncio.create_task(self._agent_send(), name="agent-send"),
            asyncio.create_task(self._freeswitch_send(), name="freeswitch-send"),
        ]
        try:
            done, pending = await asyncio.wait(self._tasks, return_when=asyncio.FIRST_COMPLETED)
            failed_senders = [
                task for task in done
                if task.get_name() in ("agent-send", "freeswitch-send")
                and task.exception() is not None
                and is_expected_media_disconnect(task.exception())
            ]
            other_failures = [
                task for task in done
                if task.get_name() not in ("agent-send", "freeswitch-send")
                and task.exception() is not None
            ]
            if failed_senders and not other_failures:
                grace_deadline = asyncio.get_running_loop().time() + SEND_CLOSE_GRACE_SEC
                waiters = pending
                if any(
                    task.get_name() in ("agent-receive", "freeswitch-receive")
                    and task.exception() is None
                    for task in done
                ):
                    waiters = {
                        task for task in pending
                        if (
                            task.get_name() == "ready-watchdog" and not self.ready.is_set()
                        ) or (
                            task.get_name() == "backpressure-watchdog" and self.agent_frames.full()
                        )
                    }
                if waiters:
                    completed, pending = await asyncio.wait(
                        waiters, timeout=SEND_CLOSE_GRACE_SEC,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    done.update(completed)
                normal_receive_finished = any(
                    task.get_name() in ("agent-receive", "freeswitch-receive")
                    and task.exception() is None
                    for task in done
                )
                watchdog_failure = any(
                    task.get_name() in ("ready-watchdog", "backpressure-watchdog")
                    and task.exception() is not None
                    for task in done
                )
                watchdogs = [
                    task for task in pending
                    if (
                        task.get_name() == "ready-watchdog" and not self.ready.is_set()
                    ) or (
                        task.get_name() == "backpressure-watchdog" and self.agent_frames.full()
                    )
                ]
                remaining = grace_deadline - asyncio.get_running_loop().time()
                if normal_receive_finished and not watchdog_failure and watchdogs:
                    completed, _ = await asyncio.wait(
                        watchdogs, timeout=max(0, remaining),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    done.update(completed)
            logger.info(
                "Media tasks completed call_id=%s tasks=%s",
                self.call_id,
                [
                    (task.get_name(), task.cancelled(), repr(task.exception()) if not task.cancelled() else None)
                    for task in done
                ],
            )
            for task in self._tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            normal_receives = {
                task.get_name() for task in done
                if task.get_name() in ("agent-receive", "freeswitch-receive")
                and task.exception() is None
            }
            ordered_tasks = sorted(
                done,
                key=lambda task: task.get_name() in ("agent-send", "freeswitch-send"),
            )
            for task in ordered_tasks:
                exception = task.exception()
                if exception is None:
                    continue
                expected_close = (
                    isinstance(exception, ConnectionClosed)
                    and task.get_name() in ("agent-send", "agent-receive")
                ) or (
                    task.get_name() == "freeswitch-send"
                    and normal_receives
                    and is_expected_media_disconnect(exception)
                )
                if not normal_receives or not expected_close:
                    raise exception
        finally:
            self.finished.set()
            logger.info(
                "Media timing summary call_id=%s stats=%s dropped_caller_frames=%d dropped_agent_frames=%d",
                self.call_id,
                {key: round(value, 1) if isinstance(value, float) else value
                 for key, value in self._media_stats.items()},
                self.dropped_caller_frames, self.dropped_agent_frames,
            )

    async def close(self):
        for task in self._tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for websocket in (self.agent_ws, self.freeswitch_ws):
            close = getattr(websocket, "close", None)
            if close:
                result = close()
                if asyncio.iscoroutine(result):
                    await result
