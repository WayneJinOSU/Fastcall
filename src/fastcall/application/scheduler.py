import asyncio
import datetime
import hashlib
import json
import logging
from dataclasses import dataclass

from fastcall_core.application.dto import MIN_STORED_DATETIME, new_id, utcnow
from fastcall_core.application.reservations import ReleaseUnauthorizedReservationUseCase
from fastcall_core.application.lock_retry import run_with_lock_retry
from fastcall_core.application.call_results import (
    CompleteTaskUseCase,
    FailContactUseCase,
    FinalizeCallUseCase,
)
from fastcall_core.application.outbound_ports import CallEventRecord
from fastcall_core.domain.errors import RobotConfigError
from fastcall.application.global_dial_quota import GlobalDialQuotaUseCase
from fastcall.application.task_control import CancelTaskUseCase


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ReservationAttempt:
    call_id: str | None
    reason: str
    contact_cursor: tuple | None = None


class DialScheduler:
    def __init__(
        self, uow_factory, dispatcher, secret_codec, phone_hmac, *,
        global_max_concurrent=50, global_calls_per_minute=60,
        reservation_timeout_sec=30, scan_interval_sec=0.5, clock=utcnow,
        deadline_grace_sec=600,
        watchdog_pre_answer_timeout_sec=300, watchdog_answered_timeout_sec=600,
        watchdog_talking_timeout_sec=3600, watchdog_grace_sec=120, watchdog_batch_limit=50,
        cell_stale_seconds=30, billing_coordinator=None, billing_enabled=False,
    ):
        self.uow_factory = uow_factory
        self.dispatcher = dispatcher
        self.secret_codec = secret_codec
        self.phone_hmac = phone_hmac
        self.global_max_concurrent = global_max_concurrent
        self.global_calls_per_minute = global_calls_per_minute
        self.reservation_timeout_sec = reservation_timeout_sec
        self.scan_interval_sec = scan_interval_sec
        self.clock = clock
        self.deadline_grace_sec = deadline_grace_sec
        self.watchdog_pre_answer_timeout_sec = watchdog_pre_answer_timeout_sec
        self.watchdog_answered_timeout_sec = watchdog_answered_timeout_sec
        self.watchdog_talking_timeout_sec = watchdog_talking_timeout_sec
        self.watchdog_grace_sec = watchdog_grace_sec
        self.watchdog_batch_limit = watchdog_batch_limit
        self.cell_stale_seconds = cell_stale_seconds
        self.billing_coordinator = billing_coordinator
        self.billing_enabled = billing_enabled

    def _phone(self, contact):
        return self.secret_codec.decrypt(
            contact.phone_ciphertext, contact.encryption_key_version
        )

    def _hmac_versions(self, uow, contact, phone=None):
        phone = phone or self._phone(contact)
        return self.phone_hmac.all_versions(phone)

    async def recover_expired_reservations(self):
        now = self.clock()
        uow = self.uow_factory()
        try:
            expired = uow.scheduling.list_expired_reservations(now)
        finally:
            uow.close()
        recovered = []
        for expired_call in expired:
            try:
                await run_with_lock_retry(
                    lambda: self._recover_reservation(expired_call.id)
                )
                recovered.append(expired_call.id)
            except Exception:
                logger.exception("Failed to recover expired reservation call_id=%s", expired_call.id)
        return recovered

    async def _recover_reservation(self, call_id):
        uow = self.uow_factory()
        try:
            ReleaseUnauthorizedReservationUseCase(uow, self.clock).execute(call_id)
        except Exception:
            uow.rollback()
            raise
        finally:
            uow.close()

    def complete_finished_tasks(self, now):
        uow = self.uow_factory()
        try:
            for task in uow.scheduling.list_completable_tasks():
                try:
                    completed = CompleteTaskUseCase(uow, self.clock).execute(task.id, now=now, commit=False)
                    if completed is not None:
                        logger.info("Task completed by scheduler: task_id=%s", task.id)
                    uow.commit()
                except Exception:
                    uow.rollback()
                    logger.exception("Failed to complete task_id=%s", task.id)
        finally:
            uow.close()

    async def stop_deadline_exceeded_tasks(self, now):
        hard_stop_before = now - datetime.timedelta(seconds=self.deadline_grace_sec)
        uow = self.uow_factory()
        try:
            expired = uow.scheduling.list_deadline_exceeded_tasks(hard_stop_before)
        finally:
            uow.close()
        for task in expired:
            uow = self.uow_factory()
            try:
                logger.warning(
                    "Task deadline+grace exceeded; force stopping task_id=%s end_at=%s",
                    task.id, task.scheduled_end_at,
                )
                # hangup_client=None：挂断只写 call.hangup_requested 持久化队列，
                # 由 Adapter 对账执行，扫描循环里不做网络调用。
                await CancelTaskUseCase(uow, None, self.clock).execute(
                    task.id, task.state_version, reason="TASK_DEADLINE_EXCEEDED"
                )
            except Exception:
                uow.rollback()
                logger.exception("Failed to stop deadline-exceeded task_id=%s", task.id)
            finally:
                uow.close()

    def _watchdog_timeouts(self):
        return {
            "dialing": self.watchdog_pre_answer_timeout_sec,
            "ringing": self.watchdog_pre_answer_timeout_sec,
            "answered": self.watchdog_answered_timeout_sec,
            "talking": self.watchdog_talking_timeout_sec,
        }

    @staticmethod
    def _stage_time(call):
        if call.status == "talking":
            return call.conversation_started_at or call.answered_at or call.created_at
        if call.status == "answered":
            return call.answered_at or call.created_at
        if call.status == "ringing":
            return call.ringing_at or call.dialing_at or call.created_at
        if call.status == "dialing":
            return call.dialing_at or call.created_at
        return call.created_at

    def _enqueue_watchdog_hangup(self, uow, call, now):
        payload = {
            "task_id": call.task_id, "contact_id": call.contact_id,
            "call_id": call.id, "reason": "WATCHDOG_TIMEOUT",
            "observed_status": call.status, "expected_state_version": call.state_version,
        }
        payload_hash = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        uow.call_events.enqueue(CallEventRecord(
            id=new_id("evt"), source="fastcall",
            event_id=f"call.hangup_requested:watchdog:{call.id}:{call.state_version}",
            event_type="call.hangup_requested", task_id=call.task_id,
            contact_id=call.contact_id, call_id=call.id, occurred_at=now,
            received_at=now, payload_json=payload, payload_hash=payload_hash,
            process_status="pending", process_owner=None, process_lease_until=None,
            process_attempts=0, next_process_at=now, processed_at=None, last_error=None,
        ))

    async def watchdog_stale_calls(self, now):
        uow = self.uow_factory()
        try:
            stale = uow.scheduling.list_stale_active_calls(
                now,
                pre_answer_timeout_sec=self.watchdog_pre_answer_timeout_sec,
                answered_timeout_sec=self.watchdog_answered_timeout_sec,
                talking_timeout_sec=self.watchdog_talking_timeout_sec,
                limit=self.watchdog_batch_limit,
            )
        finally:
            uow.close()
        timeouts = self._watchdog_timeouts()
        for call in stale:
            stage_time = self._stage_time(call)
            timeout = timeouts.get(call.status, self.watchdog_pre_answer_timeout_sec)
            grace_deadline = stage_time + datetime.timedelta(seconds=timeout + self.watchdog_grace_sec)
            uow = self.uow_factory()
            try:
                hangup_event_id = f"call.hangup_requested:watchdog:{call.id}:{call.state_version}"
                hangup_requested = uow.call_events.has_event_id("fastcall", hangup_event_id)
                if grace_deadline <= now and hangup_requested:
                    logger.warning(
                        "Watchdog still waiting for confirmed channel termination call_id=%s task_id=%s status=%s",
                        call.id, call.task_id, call.status,
                    )
                elif not hangup_requested:
                    logger.warning(
                        "Watchdog requesting hangup for stale call_id=%s status=%s stage_time=%s",
                        call.id, call.status, stage_time,
                    )
                    self._enqueue_watchdog_hangup(uow, call, now)
                uow.commit()
            except Exception:
                uow.rollback()
                logger.exception("Watchdog handling failed call_id=%s", call.id)
            finally:
                uow.close()

    async def _reserve_contact(self, task, now, after_contact=None):
        uow = self.uow_factory()
        try:
            GlobalDialQuotaUseCase(uow, self.clock).initialize(
                self.global_max_concurrent, self.global_calls_per_minute, commit=False
            )
            uow.scheduling.promote_due_retries(task.id, now)
            contacts = uow.contacts.list_due(task.id, now, after=after_contact, limit=1)
            if not contacts:
                uow.commit()
                return _ReservationAttempt(None, "idle", after_contact)
            contact = contacts[0]
            contact_cursor = (
                contact.next_call_at or MIN_STORED_DATETIME,
                contact.import_seq,
                contact.id,
            )
            try:
                phone = self._phone(contact)
            except RobotConfigError as error:
                if error.code != "DECRYPTION_FAILED":
                    raise
                FailContactUseCase(uow, self.clock).execute(
                    contact.id, error.code, error.code, now=now, commit=False,
                )
                uow.commit()
                logger.warning(
                    "Contact marked failed after decryption error task_id=%s contact_id=%s",
                    task.id, contact.id,
                )
                return _ReservationAttempt(None, "contact_failed", contact_cursor)
            hmac_versions = self._hmac_versions(uow, contact, phone)
            block = uow.blacklist.get_active_block(
                hmac_versions, now, task.organization_id, task.tenant_id
            )
            if block is not None and block.expires_at is None:
                FailContactUseCase(uow, self.clock).execute(
                    contact.id, "CALL_BLACKLISTED", "CALL_BLACKLISTED",
                    now=now, commit=False,
                )
                uow.commit()
                return _ReservationAttempt(None, "contact_failed", contact_cursor)
            if block is not None:
                uow.contacts.defer_until(
                    contact.id, contact.state_version, block.expires_at, now
                )
                uow.commit()
                return _ReservationAttempt(None, "contact_deferred", contact_cursor)
            call_id = new_id("call")
            reservation = uow.scheduling.reserve_dialable(
                contact.id,
                call_id,
                new_id("origin"),
                now,
                now + datetime.timedelta(seconds=self.reservation_timeout_sec),
                hmac_versions,
                auto_route=True,
                phone=phone,
                cell_stale_seconds=self.cell_stale_seconds,
                clock=self.clock,
            )
            if reservation.call is None:
                contact = uow.contacts.get(contact.id)
                if (
                    reservation.reason == "no_eligible_route"
                    and contact.pending_failover_from_call_id is not None
                ):
                    parent = uow.calls.get(contact.pending_failover_from_call_id)
                    FinalizeCallUseCase(uow, self.clock).execute(
                        parent.id, parent.status, parent.result_code, "failed",
                        allow_retry=True, contact_only=True, commit=False,
                    )
                    uow.commit()
                    return _ReservationAttempt(None, "contact_failed", contact_cursor)
                uow.rollback()
                return _ReservationAttempt(None, reservation.reason, contact_cursor)
            if self.billing_coordinator is not None:
                self.billing_coordinator.create_context(
                    uow, reservation.call, task, phone, self.billing_enabled, now
                )
            uow.commit()
            return _ReservationAttempt(call_id, "reserved", contact_cursor)
        except Exception:
            uow.rollback()
            raise
        finally:
            uow.close()

    async def maintain_once(self):
        await self.recover_expired_reservations()
        now = self.clock()
        self.complete_finished_tasks(now)
        await self.stop_deadline_exceeded_tasks(now)
        await self.watchdog_stale_calls(now)
        uow = self.uow_factory()
        try:
            uow.scheduling.promote_scheduled_tasks(now)
            uow.commit()
        finally:
            uow.close()

    @staticmethod
    def _task_cursor(task):
        return (
            task.last_dispatched_at or MIN_STORED_DATETIME,
            task.created_at,
            task.id,
        )

    def _list_tasks(self, after=None):
        uow = self.uow_factory()
        try:
            tasks = []
            while True:
                page = uow.scheduling.list_running_tasks(after=after)
                tasks.extend(page)
                if len(page) < 200:
                    return tasks
                after = self._task_cursor(page[-1])
        finally:
            uow.close()

    async def _dispatch_batch(self, *, stop_after_one, use_task_cursor):
        after_task = getattr(self, "_dial_after", None) if use_task_cursor else None
        tasks = self._list_tasks(after_task)
        if use_task_cursor and not tasks and after_task is not None:
            self._dial_after = None
            tasks = self._list_tasks()
        created = []
        now = self.clock()
        for task in tasks:
            if use_task_cursor:
                self._dial_after = self._task_cursor(task)
            after_contact = None
            while True:
                attempt = await run_with_lock_retry(
                    lambda: self._reserve_contact(task, now, after_contact)
                )
                after_contact = attempt.contact_cursor
                if attempt.call_id is not None:
                    created.append(attempt.call_id)
                    try:
                        await self.dispatcher.dispatch(attempt.call_id)
                    except Exception as error:
                        logger.warning(
                            "Dispatch rejected for call_id=%s: %s",
                            attempt.call_id, type(error).__name__,
                        )
                    break
                if attempt.reason == "idle":
                    break
                if attempt.reason in ("contact_failed", "contact_deferred") and not stop_after_one:
                    break
                if attempt.reason in ("global_rate_limited", "global_capacity_exceeded"):
                    return created
                if attempt.reason in (
                    "not_found", "task_not_running", "outside_calling_window",
                    "task_rate_limited", "task_capacity_exceeded", "robot_disabled",
                    "app_quota_missing", "app_backpressure",
                ):
                    break
            if created and stop_after_one:
                break
        return created

    async def dial_once(self):
        created = await self._dispatch_batch(stop_after_one=True, use_task_cursor=True)
        return created[0] if created else None

    async def scan_once(self):
        await self.maintain_once()
        return await self._dispatch_batch(stop_after_one=False, use_task_cursor=False)

    async def _wait(self, stop_event):
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=self.scan_interval_sec)
        except asyncio.TimeoutError:
            pass

    async def _maintenance_loop(self, stop_event):
        while not stop_event.is_set():
            await self.maintain_once()
            await self._wait(stop_event)

    async def _dial_loop(self, stop_event):
        while not stop_event.is_set():
            await self.dial_once()
            await self._wait(stop_event)

    async def run(self, stop_event=None):
        stop_event = stop_event or asyncio.Event()
        self._dial_after = None
        async with asyncio.TaskGroup() as group:
            group.create_task(self._maintenance_loop(stop_event))
            group.create_task(self._dial_loop(stop_event))
