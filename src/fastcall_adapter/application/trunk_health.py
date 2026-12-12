import datetime

from fastcall_core.application.dto import utcnow
from fastcall_core.infrastructure.routing_orm import SipTrunkHealthModel
from fastcall_adapter.application.cells import CellRegistrationError


class TrunkHealthService:
    def __init__(self, uow_factory, gateway, clock=utcnow, cell_registration=None):
        self.uow_factory = uow_factory
        self.gateway = gateway
        self.clock = clock
        self.cell_registration = cell_registration

    async def run_once(self):
        if self.cell_registration is not None:
            await self.cell_registration.assert_current()
        await self.gateway.check_telephony_capability()
        uow = self.uow_factory()
        try:
            trunks = list(uow.health.list_trunks())
        finally:
            uow.close()
        for trunk in trunks:
            if self.cell_registration is not None:
                await self.cell_registration.assert_current()
            try:
                result = await self.gateway.probe_gateway(trunk.code, trunk.register)
            except Exception:
                await self._record(
                    trunk, success=False, present=True,
                    registration_state="unknown", error_code="GATEWAY_UNAVAILABLE",
                )
            else:
                await self._record(
                    trunk, success=True, present=True,
                    registration_state=result["registration_state"], error_code=None,
                )

    async def _record(self, trunk, success, present, registration_state, error_code):
        trunk_id = trunk.id
        now = self.clock()
        if self.cell_registration is not None:
            await self.cell_registration.assert_current()
        uow = self.uow_factory()
        try:
            cell_id = self.cell_registration.cell_id if self.cell_registration else "cell-default"
            health = uow.health.get_for_update(trunk_id, cell_id)
            if health is not None and self.cell_registration is not None and (
                health.freeswitch_instance_id != self.cell_registration.freeswitch_instance_id
                or health.registration_epoch != self.cell_registration.registration_epoch
            ):
                raise CellRegistrationError("Trunk health belongs to a stale Cell writer")
            if health is None:
                health = self._new_health(trunk_id, cell_id)
                uow.health.add(health)
            if self.cell_registration is not None:
                health.freeswitch_instance_id = self.cell_registration.freeswitch_instance_id
                health.registration_epoch = self.cell_registration.registration_epoch
            health.inventory_present = present
            health.registration_state = registration_state
            health.observed_at = now
            health.last_error_code = error_code
            if success:
                health.health_observed_config_revision = trunk.config_revision
                health.last_success_at = now
                health.consecutive_successes += 1
                health.consecutive_failures = 0
                if health.unhealthy_reason == "dial_technical":
                    if (
                        health.health_state == "unhealthy"
                        and health.last_failure_at is not None
                        and now >= health.last_failure_at + datetime.timedelta(seconds=60)
                    ):
                        health.health_state = "recovering"
                elif health.health_state in {"unknown", "healthy"}:
                    health.health_state = "healthy"
                elif health.consecutive_successes >= 2:
                    health.health_state = "healthy"
                    health.unhealthy_reason = "none"
            else:
                health.last_failure_at = now
                health.consecutive_failures += 1
                health.consecutive_successes = 0
                if health.consecutive_failures >= 3:
                    health.health_state = "unhealthy"
                    if health.unhealthy_reason != "dial_technical":
                        health.unhealthy_reason = "gateway_or_inventory"
                elif health.health_state != "unhealthy":
                    health.health_state = "suspect"
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        finally:
            uow.close()

    @staticmethod
    def _new_health(trunk_id, cell_id="cell-default"):
        return SipTrunkHealthModel(
            cell_id=cell_id, trunk_id=trunk_id, inventory_present=False, health_state="unknown",
            registration_state="unknown", observed_at=None, last_success_at=None,
            last_failure_at=None, consecutive_failures=0, consecutive_successes=0,
            last_error_code=None, unhealthy_reason="none",
            recent_window_started_at=None, recent_technical_failure_count=0,
            recent_distinct_failure_call_count=0, recovering_probe_call_id=None,
            probe_lease_until=None,
        )


def record_dial_technical_failure(uow, call, reason, now):
    health = uow.health.get_for_update(call.trunk_id, call.cell_id or "cell-default")
    if (
        health is not None
        and health.freeswitch_instance_id is not None
        and call.freeswitch_instance_id is not None
        and health.freeswitch_instance_id != call.freeswitch_instance_id
    ):
        return
    if health is None:
        return
    if (
        health.recent_window_started_at is None
        or now - health.recent_window_started_at >= datetime.timedelta(seconds=60)
    ):
        health.recent_window_started_at = now
        health.recent_technical_failure_count = 0
        health.recent_distinct_failure_call_count = 0
    health.recent_technical_failure_count += 1
    health.recent_distinct_failure_call_count += 1
    health.consecutive_failures += 1
    health.consecutive_successes = 0
    health.last_failure_at = now
    health.last_error_code = reason
    if health.recovering_probe_call_id == call.id:
        health.recovering_probe_call_id = None
        health.probe_lease_until = None
    if (
        reason == "GATEWAY_DOWN"
        or health.recent_distinct_failure_call_count >= 2
        or health.health_state == "recovering"
    ):
        health.health_state = "unhealthy"
        health.unhealthy_reason = "dial_technical"


def record_recovery_evidence(uow, call, event_type, raw_sip_status, now):
    health = uow.health.get_for_update(call.trunk_id, call.cell_id or "cell-default")
    if (
        health is not None
        and health.freeswitch_instance_id is not None
        and call.freeswitch_instance_id is not None
        and health.freeswitch_instance_id != call.freeswitch_instance_id
    ):
        return
    if (
        health is None
        or health.health_state != "recovering"
        or health.recovering_probe_call_id != call.id
    ):
        return
    terminal = event_type in {"CHANNEL_DESTROY", "CHANNEL_HANGUP_COMPLETE"}
    recovered = (
        event_type in {"CHANNEL_PROGRESS", "CHANNEL_PROGRESS_MEDIA", "CHANNEL_ANSWER"}
        or raw_sip_status == "486"
    )
    if recovered:
        health.health_state = "healthy"
        health.unhealthy_reason = "none"
        health.consecutive_failures = 0
        health.recent_window_started_at = None
        health.recent_technical_failure_count = 0
        health.recent_distinct_failure_call_count = 0
        health.last_success_at = now
        health.observed_at = now
    if recovered or terminal:
        health.recovering_probe_call_id = None
        health.probe_lease_until = None
