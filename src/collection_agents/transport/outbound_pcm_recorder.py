import asyncio
import json
import logging
import os
import queue
import re
import threading
import time
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path


logger = logging.getLogger(__name__)
_STOP = object()
_SAFE_CALL_ID = re.compile(r"[A-Za-z0-9_-]+")
CLOSE_TIMEOUT_SECONDS = 5.0


class OutboundPcmRecorder:
    def __init__(
        self,
        call_id: str,
        directory: str | Path,
        *,
        sample_rate: int = 8000,
        channels: int = 1,
        queue_size: int = 512,
    ):
        if not _SAFE_CALL_ID.fullmatch(call_id):
            raise ValueError("PCM capture requires a non-empty filename-safe call_id")
        self.call_id = call_id
        self.session_id = uuid.uuid4().hex
        self.sample_rate = sample_rate
        self.channels = channels
        self.queue_size = queue_size
        self.path = Path(directory) / f"{call_id}-{self.session_id}.wav"
        self.metadata_path = self.path.with_suffix(".json")
        self.path.parent.mkdir(parents=True, exist_ok=True)

        self.started_at = datetime.now(timezone.utc)
        self.started_monotonic = time.monotonic()
        self.first_message_at = None
        self.first_message_monotonic = None
        self.sent_message_count = 0
        self.sent_bytes = 0
        self.recorded_message_count = 0
        self.recorded_bytes = 0
        self.skipped_message_count = 0
        self.skipped_bytes = 0
        self.failed_message_count = 0
        self.failed_bytes = 0
        self.dropped_message_count = 0
        self.dropped_bytes = 0
        self.write_error_count = 0
        self.close_timed_out = False

        self._messages = []
        self._worker_dropped_message_count = 0
        self._worker_dropped_bytes = 0
        self._queue = queue.Queue(maxsize=queue_size)
        self._closed = False
        self._write_failed = False
        self._wave = wave.open(str(self.path), "wb")
        self._wave.setnchannels(channels)
        self._wave.setsampwidth(2)
        self._wave.setframerate(sample_rate)
        try:
            self._thread = threading.Thread(
                target=self._run,
                name=f"outbound-pcm-{call_id}",
                daemon=True,
            )
            self._thread.start()
        except Exception:
            self._wave.close()
            raise

    def _append_message(self, payload: bytes, status: str) -> dict:
        attempted_monotonic = time.monotonic()
        if self.first_message_monotonic is None:
            self.first_message_monotonic = attempted_monotonic
            self.first_message_at = datetime.now(timezone.utc)
        message = {
            "sequence": len(self._messages) + 1,
            "monotonic_offset_seconds": attempted_monotonic - self.first_message_monotonic,
            "byte_count": len(payload),
            "status": status,
            "recorded": False,
        }
        self._messages.append(message)
        return message

    def record(self, payload: bytes) -> None:
        if self._closed:
            return
        message = self._append_message(payload, "queued")
        self.sent_message_count += 1
        self.sent_bytes += len(payload)
        try:
            self._queue.put_nowait((message, payload))
        except queue.Full:
            message["status"] = "dropped"
            self.dropped_message_count += 1
            self.dropped_bytes += len(payload)

    def mark_skipped(self, payload: bytes) -> None:
        self._append_message(payload, "skipped")
        self.skipped_message_count += 1
        self.skipped_bytes += len(payload)

    def mark_failed(self, payload: bytes) -> None:
        self._append_message(payload, "failed")
        self.failed_message_count += 1
        self.failed_bytes += len(payload)

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is _STOP:
                    return
                message, payload = item
                if self._write_failed:
                    message["status"] = "dropped"
                    self._worker_dropped_message_count += 1
                    self._worker_dropped_bytes += len(payload)
                    continue
                try:
                    self._wave.writeframes(payload)
                    message["status"] = "recorded"
                    message["recorded"] = True
                    self.recorded_message_count += 1
                    self.recorded_bytes += len(payload)
                except Exception as exc:
                    message["status"] = "write_failed"
                    self._write_failed = True
                    self.write_error_count += 1
                    self._worker_dropped_message_count += 1
                    self._worker_dropped_bytes += len(payload)
                    logger.error(
                        "Outbound PCM capture write failed for call_id=%s: %s",
                        self.call_id,
                        exc,
                    )
            finally:
                self._queue.task_done()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await asyncio.wait_for(
                asyncio.to_thread(self._finish),
                timeout=CLOSE_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            self.close_timed_out = True
            logger.error(
                "Outbound PCM capture close timed out for call_id=%s; "
                "background finalization will continue",
                self.call_id,
            )
        except Exception as exc:
            logger.error(
                "Outbound PCM capture finalization failed for call_id=%s: %s",
                self.call_id,
                exc,
            )

    def _finish(self) -> None:
        self._queue.put(_STOP)
        self._thread.join()
        try:
            self._wave.close()
        except Exception as exc:
            self.write_error_count += 1
            logger.error(
                "Outbound PCM capture close failed for call_id=%s: %s",
                self.call_id,
                exc,
            )
        total_dropped_messages = (
            self.dropped_message_count + self._worker_dropped_message_count
        )
        total_dropped_bytes = self.dropped_bytes + self._worker_dropped_bytes
        metadata = {
            "call_id": self.call_id,
            "session_id": self.session_id,
            "capture_point": "successful_pipecat_websocket_send_bytes",
            "encoding": "pcm_s16le",
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "sample_width_bytes": 2,
            "queue_size": self.queue_size,
            "started_at": self.started_at.isoformat(),
            "first_message_at": (
                self.first_message_at.isoformat() if self.first_message_at else None
            ),
            "ended_at": datetime.now(timezone.utc).isoformat(),
            "elapsed_monotonic_seconds": time.monotonic() - self.started_monotonic,
            "messages": self._messages,
            "message_attempt_count": len(self._messages),
            "sent_message_count": self.sent_message_count,
            "sent_bytes": self.sent_bytes,
            "recorded_message_count": self.recorded_message_count,
            "recorded_bytes": self.recorded_bytes,
            "skipped_message_count": self.skipped_message_count,
            "skipped_bytes": self.skipped_bytes,
            "failed_message_count": self.failed_message_count,
            "failed_bytes": self.failed_bytes,
            "dropped_message_count": total_dropped_messages,
            "dropped_bytes": total_dropped_bytes,
            "write_error_count": self.write_error_count,
            "close_timed_out": self.close_timed_out,
            "status": (
                "complete"
                if not total_dropped_messages
                and not self.skipped_message_count
                and not self.failed_message_count
                and not self.write_error_count
                and not self.close_timed_out
                else "degraded"
            ),
        }
        temporary_path = self.metadata_path.with_suffix(".json.tmp")
        temporary_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary_path.replace(self.metadata_path)


def create_outbound_pcm_recorder(call_id: str) -> OutboundPcmRecorder | None:
    enabled = os.getenv("COLLECTION_AGENT_PCM_CAPTURE_ENABLED", "").strip().lower()
    if enabled not in {"1", "true", "yes", "on"}:
        return None
    directory = os.getenv(
        "COLLECTION_AGENT_PCM_CAPTURE_DIR",
        "/app/data/recordings",
    )
    try:
        recorder = OutboundPcmRecorder(call_id, directory)
    except Exception as exc:
        logger.error("Outbound PCM capture disabled for this call: %s", exc)
        return None
    logger.info(
        "Outbound PCM capture enabled: call_id=%s path=%s",
        call_id,
        recorder.path,
    )
    return recorder
