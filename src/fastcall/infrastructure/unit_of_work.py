from fastcall_core.infrastructure.outbound_unit_of_work import SqlAlchemyOutboundUnitOfWork
from fastcall.infrastructure.billing_cost_repository import SqlAlchemyBillingCostRepository
from fastcall.infrastructure.billing_repository import SqlAlchemyBillingRepository
from fastcall.infrastructure.line_cost_repository import SqlAlchemyLineCostRepository
from fastcall.infrastructure.credential_repository import SqlAlchemyCredentialRepository
from fastcall.infrastructure.callback_repository import SqlAlchemyCallbackRepository
from fastcall.infrastructure.event_worker_repository import SqlAlchemyEventWorkerRepository
from fastcall.infrastructure.query_repository import SqlAlchemyOutboundQueryRepository
from fastcall.infrastructure.repositories import (
    SqlAlchemyAuditLogRepository,
    SqlAlchemyConsoleUserRepository,
    SqlAlchemyRobotAppRepository,
    SqlAlchemyRobotReleaseRepository,
    SqlAlchemyRobotVersionRepository,
)
from fastcall.infrastructure.scheduler_repository import (
    SqlAlchemySchedulerRepository,
    SqlAlchemySchedulingCallRepository,
    SqlAlchemySchedulingContactRepository,
)
from fastcall.infrastructure.routing_repository import SqlAlchemyRoutingRepository
from fastcall.infrastructure.task_control_repository import SqlAlchemyTaskControlRepository
from fastcall.infrastructure.tenant_repository import SqlAlchemyTenantRepository
from fastcall.infrastructure.webhook_repository import SqlAlchemyWebhookWorkerRepository


class SqlAlchemyUnitOfWork(SqlAlchemyOutboundUnitOfWork):
    def __init__(self, session, result_changed_enabled=None, cell_stale_seconds=30):
        super().__init__(session, result_changed_enabled)
        self.billing = SqlAlchemyBillingRepository(session)
        self.billing_costs = SqlAlchemyBillingCostRepository(session)
        self.line_costs = SqlAlchemyLineCostRepository(session)
        self.contacts = SqlAlchemySchedulingContactRepository(session)
        self.calls = SqlAlchemySchedulingCallRepository(session)
        self.apps = SqlAlchemyRobotAppRepository(session)
        self.versions = SqlAlchemyRobotVersionRepository(session)
        self.releases = SqlAlchemyRobotReleaseRepository(session)
        self.audits = SqlAlchemyAuditLogRepository(session)
        self.scheduling = SqlAlchemySchedulerRepository(session)
        self.queries = SqlAlchemyOutboundQueryRepository(session)
        self.task_control = SqlAlchemyTaskControlRepository(session)
        self.webhook_worker = SqlAlchemyWebhookWorkerRepository(session)
        self.event_worker = SqlAlchemyEventWorkerRepository(session)
        self.console_users = SqlAlchemyConsoleUserRepository(session)
        self.tenants = SqlAlchemyTenantRepository(session)
        self.credentials = SqlAlchemyCredentialRepository(session)
        self.routing = SqlAlchemyRoutingRepository(
            session, cell_stale_seconds=cell_stale_seconds
        )
        self.callbacks = SqlAlchemyCallbackRepository(session)
