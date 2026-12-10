from fastcall_core.application.call_results import FinalizeCallUseCase
from fastcall_core.application.dto import utcnow
from fastcall_core.domain.calls import CallStatus
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.outbound_tasks import TaskStatus


class ReleaseUnauthorizedReservationUseCase:
    def __init__(self, uow, clock=utcnow):
        self.uow = uow
        self.clock = clock

    def execute(
        self, call_id, commit=True, failure_code="RESERVATION_EXPIRED",
        termination_reason="RESERVATION_EXPIRED",
    ):
        call = self.uow.calls.get(call_id)
        if call.status != CallStatus.RESERVED.value or call.dial_requested_at is not None:
            raise RobotConfigError(
                "RESERVATION_NOT_RELEASABLE",
                "Only a reserved Call without dial authorization can be released",
            )
        if call.trunk_id is not None:
            self.uow.sessions.lock_routed(call_id)
        self.uow.recovery_probes.release(call_id)
        task = self.uow.tasks.get(call.task_id)
        if task.status == TaskStatus.CANCELLED.value:
            return FinalizeCallUseCase(self.uow, self.clock).execute(
                call_id, "cancelled", "CANCELLED", "cancelled",
                commit=commit, expected_state_version=call.state_version,
                termination_reason="TASK_CANCELLED",
            )
        self.uow.calls.release_unauthorized_reservation(
            call_id, call.state_version, self.clock(),
            failure_code=failure_code, termination_reason=termination_reason,
        )
        if commit:
            self.uow.commit()
        return None
