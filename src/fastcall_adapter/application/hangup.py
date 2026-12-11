import asyncio
import uuid

from fastcall_core.application.dto import utcnow
from fastcall_core.domain.calls import CallStatus, DEFAULT_CELL_ID
from fastcall_core.domain.errors import RobotConfigError
from fastcall_adapter.application.cells import CellRegistrationError


TERMINAL_HANGUP_STATUSES = {
    CallStatus.SUCCEEDED.value,
    CallStatus.FAILED.value,
    CallStatus.CANCELLED.value,
}


class HangupCallUseCase:
    def __init__(
        self, uow, gateway, cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None,
        cell_registration=None,
    ):
        self.uow = uow
        self.gateway = gateway
        self.cell_id = cell_id
        self.freeswitch_instance_id = freeswitch_instance_id
        self.cell_registration = cell_registration

    def _validate_call_cell(self, call):
        if (call.cell_id or DEFAULT_CELL_ID) != self.cell_id:
            raise RobotConfigError("CALL_CELL_MISMATCH", "Call belongs to another Adapter Cell")
        if (
            self.freeswitch_instance_id is not None
            and call.freeswitch_instance_id is not None
            and call.freeswitch_instance_id != self.freeswitch_instance_id
        ):
            raise RobotConfigError(
                "CALL_CELL_MISMATCH", "Call belongs to another FreeSWITCH incarnation"
            )

    async def execute(self, call_id):
        call = self.uow.calls.get(call_id)
        if call is None:
            raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
        self._validate_call_cell(call)
        if call.status in TERMINAL_HANGUP_STATUSES:
            return {"call_id": call_id, "hangup": "already_terminal"}
        if not call.freeswitch_uuid:
            raise RobotConfigError("CALL_CHANNEL_UNAVAILABLE", "Call has no active channel UUID")
        if self.cell_registration is not None:
            await self.cell_registration.assert_current()
        await asyncio.wait_for(
            self.gateway.kill_channel(call.freeswitch_uuid, "NORMAL_CLEARING"),
            timeout=10,
        )
        return {"call_id": call_id, "hangup": "requested"}


class ReconcileHangupsUseCase:
    def __init__(
        self, uow_factory, gateway, clock=utcnow, owner=None,
        cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None, cell_registration=None,
    ):
        self.uow_factory = uow_factory
        self.gateway = gateway
        self.clock = clock
        self.owner = owner or uuid.uuid4().hex
        self.cell_id = cell_id
        self.freeswitch_instance_id = freeswitch_instance_id
        self.cell_registration = cell_registration

    async def run_once(self):
        uow = self.uow_factory()
        try:
            instructions = uow.hangup.claim_due(
                self.clock(), self.owner, self.cell_id, self.freeswitch_instance_id
            )
            uow.commit()
        finally:
            uow.close()

        results = []
        for instruction in instructions:
            outcome = self.uow_factory()
            try:
                observed_status = instruction.payload_json.get("observed_status")
                expected_version = instruction.payload_json.get("expected_state_version")
                if observed_status:
                    # 看门狗指令持 Call 行锁执行，覆盖状态检查到 kill_channel 的窗口，
                    # 防止挂断期间 CHANNEL_* 事件把通话推进到新状态。
                    call = outcome.calls.get_for_update(instruction.call_id)
                else:
                    call = outcome.calls.get(instruction.call_id)
                if call is None:
                    raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
                if call.status in TERMINAL_HANGUP_STATUSES:
                    outcome.hangup.mark_processed(instruction.id, self.owner, self.clock())
                    outcome.commit()
                    results.append((instruction.id, "processed"))
                    continue
                if observed_status and (
                    call.status != observed_status or call.state_version != expected_version
                ):
                    # 看门狗指令只在通话仍处于触发时状态才有效；状态已推进则丢弃，
                    # 避免挂断已恢复正常的通话。deadline/人工取消不带此栅栏。
                    outcome.hangup.mark_processed(instruction.id, self.owner, self.clock())
                    outcome.commit()
                    results.append((instruction.id, "stale"))
                    continue
                await HangupCallUseCase(
                    outcome, self.gateway, self.cell_id, self.freeswitch_instance_id,
                    cell_registration=self.cell_registration,
                ).execute(call.id)
                outcome.hangup.defer(instruction.id, self.owner, self.clock())
                outcome.commit()
                results.append((instruction.id, "waiting"))
            except CellRegistrationError:
                outcome.rollback()
                raise
            except Exception as error:
                outcome.rollback()
                outcome.hangup.defer(
                    instruction.id, self.owner, self.clock(), type(error).__name__
                )
                outcome.commit()
                results.append((instruction.id, "retrying"))
            finally:
                outcome.close()
        return results
