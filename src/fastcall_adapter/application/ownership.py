class AdapterOwnershipService:
    def __init__(self, uow_factory, adapter_boot_id, lease_seconds=30):
        self.uow_factory = uow_factory
        self.adapter_boot_id = adapter_boot_id
        self.lease_seconds = lease_seconds

    def initialize(self):
        return self.run_once()

    def run_once(self):
        uow = self.uow_factory()
        try:
            adopted = uow.ownership.adopt_legacy_calls(
                self.adapter_boot_id, self.lease_seconds
            )
            taken_over = uow.ownership.takeover_expired_calls(
                self.adapter_boot_id, self.lease_seconds
            )
            renewed = uow.ownership.renew_leases(
                self.adapter_boot_id, self.lease_seconds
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
