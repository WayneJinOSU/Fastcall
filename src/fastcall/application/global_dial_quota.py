import datetime

from fastcall_core.application.dto import isoformat, new_id, utcnow
from fastcall_core.application.outbound_ports import SchedulerStateRecord
from fastcall_core.application.records import AuditEntry
from fastcall_core.domain.errors import RobotConfigError


def _validate_quota(max_concurrent_calls, calls_per_minute):
    for value in (max_concurrent_calls, calls_per_minute):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10000:
            raise RobotConfigError(
                "INVALID_GLOBAL_QUOTA",
                "Global concurrent calls and CPM must be integers between 1 and 10000",
            )


class GlobalDialQuotaUseCase:
    def __init__(self, uow, clock=utcnow):
        self.uow = uow
        self.clock = clock

    def _view(self, state):
        return {
            "max_concurrent_calls": state.max_concurrent_calls,
            "calls_per_minute": state.calls_per_minute,
            "quota_version": state.quota_version,
            "active_call_count": self.uow.calls.count_active(),
            "updated_at": isoformat(state.updated_at) if state.updated_at else None,
        }

    def get(self):
        state = self.uow.scheduler_state.get() or SchedulerStateRecord(
            id=1, next_dial_at=None, max_concurrent_calls=None,
            calls_per_minute=None, quota_version=0, updated_at=None,
        )
        return self._view(state)

    def initialize(self, max_concurrent_calls, calls_per_minute, commit=True):
        _validate_quota(max_concurrent_calls, calls_per_minute)
        try:
            state = self.uow.scheduler_state.initialize()
            if state.quota_version == 0:
                now = self.clock()
                state.max_concurrent_calls = max_concurrent_calls
                state.calls_per_minute = calls_per_minute
                state.quota_version = 1
                state.updated_at = now
                self.uow.scheduler_state.save(state)
            if commit:
                self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return self._view(state)

    def update(
        self, max_concurrent_calls, calls_per_minute, expected_quota_version, actor
    ):
        _validate_quota(max_concurrent_calls, calls_per_minute)
        try:
            state = self.uow.scheduler_state.initialize()
            if state.quota_version != expected_quota_version:
                raise RobotConfigError(
                    "GLOBAL_QUOTA_VERSION_CONFLICT", "Global dial quota has changed"
                )
            now = self.clock()
            if calls_per_minute != state.calls_per_minute:
                state.next_dial_at = now + datetime.timedelta(seconds=60 / calls_per_minute)
            state.max_concurrent_calls = max_concurrent_calls
            state.calls_per_minute = calls_per_minute
            state.quota_version += 1
            state.updated_at = now
            self.uow.scheduler_state.save(state)
            self.uow.audits.append(AuditEntry(
                id=new_id("audit"), actor=actor, action="scheduler.quota.update",
                object_type="scheduler_state", object_id="1", app_version_id=None,
                config_hash=None,
                detail_json={
                    "max_concurrent_calls": max_concurrent_calls,
                    "calls_per_minute": calls_per_minute,
                    "quota_version": state.quota_version,
                },
                created_at=now,
            ))
            self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return self._view(state)
