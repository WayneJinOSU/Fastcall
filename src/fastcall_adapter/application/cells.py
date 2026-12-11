import asyncio

from fastcall_core.application.call_results import FinalizeCallUseCase


class CellRegistrationError(RuntimeError):
    pass


class CellRegistrationService:
    def __init__(
        self, uow_factory, gateway, cell_id, dispatch_url, max_concurrent_calls,
        adapter_boot_id,
    ):
        self.uow_factory = uow_factory
        self.gateway = gateway
        self.cell_id = cell_id
        self.dispatch_url = dispatch_url
        self.max_concurrent_calls = max_concurrent_calls
        self.adapter_boot_id = adapter_boot_id
        self.freeswitch_instance_id = None
        self.registration_epoch = 0
        self.lifecycle_lock = asyncio.Lock()

    async def initialize(self):
        self.freeswitch_instance_id = await self.gateway.instance_id()
        uow = self.uow_factory()
        try:
            self.registration_epoch = uow.cells.register(
                self.cell_id,
                self.dispatch_url,
                self.max_concurrent_calls,
                self.adapter_boot_id,
                self.freeswitch_instance_id,
            )
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        finally:
            uow.close()

        uow = self.uow_factory()
        try:
            cell = uow.cells.get(self.cell_id)
            old_calls = uow.cells.list_old_incarnation_calls(
                self.cell_id, self.freeswitch_instance_id,
                cell.previous_freeswitch_instance_id,
            )
            for call in old_calls:
                FinalizeCallUseCase(uow).execute(
                    call.id, "failed", "FREESWITCH_RESTARTED", "failed",
                    failure_code="FREESWITCH_RESTARTED",
                    termination_reason="CELL_INCARNATION_CHANGED",
                    commit=False,
                )
            uow.cells.absorb_observed_events([call.id for call in old_calls])
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        finally:
            uow.close()

    async def assert_current(self):
        current_instance_id = await self.gateway.instance_id()
        if current_instance_id != self.freeswitch_instance_id:
            raise CellRegistrationError("FreeSWITCH incarnation changed; Adapter restart is required")
        uow = self.uow_factory()
        try:
            current = uow.cells.is_current(
                self.cell_id,
                self.adapter_boot_id,
                self.registration_epoch,
                self.freeswitch_instance_id,
            )
        finally:
            uow.close()
        if not current:
            raise CellRegistrationError("Adapter Cell registration ownership was lost")

    async def run_once(self):
        current_instance_id = await self.gateway.instance_id()
        if current_instance_id != self.freeswitch_instance_id:
            raise CellRegistrationError("FreeSWITCH incarnation changed; Adapter restart is required")
        uow = self.uow_factory()
        try:
            current = uow.cells.heartbeat(
                self.cell_id,
                self.adapter_boot_id,
                self.registration_epoch,
                self.freeswitch_instance_id,
            )
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        finally:
            uow.close()
        if not current:
            raise CellRegistrationError("Adapter Cell registration ownership was lost")
