from fastcall_core.domain.calls import DEFAULT_CELL_ID


class AdapterOwnershipService:
    def __init__(
        self, uow_factory, adapter_boot_id, lease_seconds=30,
        cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None,
    ):
        self.uow_factory = uow_factory
        self.adapter_boot_id = adapter_boot_id
        self.lease_seconds = lease_seconds
        self.cell_id = cell_id
        self.freeswitch_instance_id = freeswitch_instance_id

    def initialize(self):
        return self.run_once()

    def run_once(self):
        uow = self.uow_factory()
        try:
            adopted = uow.ownership.adopt_legacy_calls(
                self.adapter_boot_id, self.lease_seconds,
                self.cell_id, self.freeswitch_instance_id,
            )
            taken_over = uow.ownership.takeover_expired_calls(
                self.adapter_boot_id, self.lease_seconds,
                self.cell_id, self.freeswitch_instance_id,
            )
            renewed = uow.ownership.renew_leases(
                self.adapter_boot_id, self.lease_seconds,
                self.cell_id, self.freeswitch_instance_id,
            )
            uow.commit()
            return {
                "adopted": adopted,
                "taken_over": taken_over,
                "renewed": renewed,
            }
        except Exception:
            uow.rollback()
            raise
        finally:
            uow.close()
