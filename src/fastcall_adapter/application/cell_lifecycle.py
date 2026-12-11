from fastcall_adapter.application.cells import CellRegistrationError


class CellLifecycleService:
    def __init__(self, uow_factory, registration):
        self.uow_factory = uow_factory
        self.registration = registration

    async def drain(self):
        async with self.registration.lifecycle_lock:
            await self.registration.assert_current()
            uow = self.uow_factory()
            try:
                updated = uow.cells.set_lifecycle_drain(
                    self.registration.cell_id,
                    self.registration.adapter_boot_id,
                    self.registration.registration_epoch,
                    self.registration.freeswitch_instance_id,
                )
                if not updated:
                    raise CellRegistrationError("Adapter Cell registration ownership was lost")
                uow.commit()
            except Exception:
                uow.rollback()
                raise
            finally:
                uow.close()
        return self.status()

    def accepting(self):
        uow = self.uow_factory()
        try:
            return uow.cells.is_accepting(
                self.registration.cell_id,
                self.registration.adapter_boot_id,
                self.registration.registration_epoch,
                self.registration.freeswitch_instance_id,
            )
        finally:
            uow.close()

    def status(self):
        uow = self.uow_factory()
        try:
            cell = uow.cells.get(self.registration.cell_id)
            active_calls = uow.cells.count_active(self.registration.cell_id)
            return {
                "cell_id": self.registration.cell_id,
                "admin_status": cell.admin_status if cell is not None else None,
                "lifecycle_drain_epoch": (
                    cell.lifecycle_drain_epoch if cell is not None else None
                ),
                "active_calls": active_calls,
                "accepting": uow.cells.is_accepting(
                    self.registration.cell_id,
                    self.registration.adapter_boot_id,
                    self.registration.registration_epoch,
                    self.registration.freeswitch_instance_id,
                ),
            }
        finally:
            uow.close()
