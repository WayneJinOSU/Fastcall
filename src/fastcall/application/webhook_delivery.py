from fastcall_core.application.dto import utcnow
from fastcall_core.domain.tenancy import DEFAULT_TENANT_SCOPE


class ResetWebhookDeliveryUseCase:
    def __init__(self, uow, clock=utcnow, scope=DEFAULT_TENANT_SCOPE):
        self.uow = uow
        self.clock = clock
        self.scope = scope

    def execute(self, delivery_id):
        self.uow.webhook_worker.reset_failed(
            delivery_id, self.clock(), self.scope.tenant_id
        )
        self.uow.commit()
        return {"delivery_id": delivery_id, "status": "pending"}
