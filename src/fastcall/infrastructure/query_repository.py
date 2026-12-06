from sqlalchemy import case, func, or_, select

from fastcall_core.application.outbound_ports import (
    OutboundCallRecord,
    OutboundTaskRecord,
    TaskContactRecord,
    WebhookDeliveryRecord,
)
from fastcall_core.domain.calls import ACTIVE_CALL_STATUSES, CallStatus
from fastcall_core.domain.outbound_tasks import TERMINAL_CONTACT_STATUSES
from fastcall_core.infrastructure.orm import RobotAppModel
from fastcall_core.infrastructure.outbound_orm import (
    OutboundCallModel,
    OutboundTaskModel,
    TaskContactModel,
    WebhookDeliveryModel,
)
from fastcall_core.infrastructure.outbound_repositories import _to_record


class SqlAlchemyOutboundQueryRepository:
    def __init__(self, session):
        self.session = session

    def all_contacts(self, task_id, tenant_id=None):
        statement = select(TaskContactModel).where(TaskContactModel.task_id == task_id)
        if tenant_id is not None:
            statement = statement.where(TaskContactModel.tenant_id == tenant_id)
        models = self.session.execute(statement).scalars().all()
        return [_to_record(TaskContactRecord, model) for model in models]

    def next_import_seq(self, task_id, tenant_id=None):
        statement = select(func.max(TaskContactModel.import_seq)).where(
            TaskContactModel.task_id == task_id
        )
        if tenant_id is not None:
            statement = statement.where(TaskContactModel.tenant_id == tenant_id)
        current = self.session.execute(statement).scalar()
        return (current or 0) + 1

    def list_tasks(
        self, *, status=None, robot_app_id=None, search=None, after=None, limit=50,
        tenant_id=None,
    ):
        statement = select(OutboundTaskModel).where(OutboundTaskModel.origin == "outbound")
        if tenant_id is not None:
            statement = statement.where(OutboundTaskModel.tenant_id == tenant_id)
        if status:
            statement = statement.where(OutboundTaskModel.status == status)
        if robot_app_id:
            statement = statement.where(OutboundTaskModel.robot_app_id == robot_app_id)
        if search:
            statement = statement.where(or_(
                OutboundTaskModel.name.contains(search, autoescape=True),
                OutboundTaskModel.customer_task_id.contains(search, autoescape=True),
            ))
        if after:
            created_at, task_id = after
            statement = statement.where(or_(
                OutboundTaskModel.created_at < created_at,
                (OutboundTaskModel.created_at == created_at) & (OutboundTaskModel.id < task_id),
            ))
        models = self.session.execute(
            statement.order_by(OutboundTaskModel.created_at.desc(), OutboundTaskModel.id.desc())
            .limit(limit + 1)
        ).scalars().all()
        return [_to_record(OutboundTaskRecord, model) for model in models]

    def robot_summaries(self, app_ids, tenant_id=None):
        ids = [app_id for app_id in set(app_ids) if app_id]
        if not ids:
            return {}
        statement = select(RobotAppModel).where(RobotAppModel.id.in_(ids))
        if tenant_id is not None:
            statement = statement.where(RobotAppModel.tenant_id == tenant_id)
        models = self.session.execute(statement).scalars().all()
        return {
            model.id: {
                "robot_code": model.app_code, "robot_name": model.name,
                "quota": {
                    "max_concurrent_calls": model.max_concurrent_calls,
                    "calls_per_minute": model.calls_per_minute,
                },
            }
            for model in models
        }

    def task_contact_counts(self, task_ids, tenant_id=None):
        if not task_ids:
            return {}
        statement = select(TaskContactModel.task_id, TaskContactModel.status, func.count()).where(
            TaskContactModel.task_id.in_(task_ids)
        )
        if tenant_id is not None:
            statement = statement.where(TaskContactModel.tenant_id == tenant_id)
        rows = self.session.execute(
            statement.group_by(TaskContactModel.task_id, TaskContactModel.status)
        ).all()
        result = {}
        for task_id, status, count in rows:
            result.setdefault(task_id, {})[status] = count
        return result

    def task_call_counts(self, task_ids, tenant_id=None):
        if not task_ids:
            return {}
        active = [status.value for status in ACTIVE_CALL_STATUSES]
        statement = select(
            OutboundCallModel.task_id,
            func.sum(case((OutboundCallModel.status.in_(active), 1), else_=0)),
            func.sum(case((
                OutboundCallModel.status == CallStatus.UNKNOWN.value, 1
            ), else_=0)),
        ).where(OutboundCallModel.task_id.in_(task_ids))
        if tenant_id is not None:
            statement = statement.where(OutboundCallModel.tenant_id == tenant_id)
        rows = self.session.execute(
            statement.group_by(OutboundCallModel.task_id)
        ).all()
        return {
            task_id: {
                "active_call_count": int(active_count or 0),
                "unknown_call_count": int(unknown_count or 0),
            }
            for task_id, active_count, unknown_count in rows
        }

    def list_contacts(
        self, task_id, *, status=None, result_code=None, after=None, limit=50,
        tenant_id=None,
    ):
        statement = select(TaskContactModel).where(TaskContactModel.task_id == task_id)
        if tenant_id is not None:
            statement = statement.where(TaskContactModel.tenant_id == tenant_id)
        if status:
            statement = statement.where(TaskContactModel.status == status)
        if result_code:
            statement = statement.where(TaskContactModel.final_result_code == result_code)
        if after:
            import_seq, contact_id = after
            statement = statement.where(or_(
                TaskContactModel.import_seq > import_seq,
                (TaskContactModel.import_seq == import_seq) & (TaskContactModel.id > contact_id),
            ))
        models = self.session.execute(
            statement.order_by(TaskContactModel.import_seq, TaskContactModel.id).limit(limit + 1)
        ).scalars().all()
        return [_to_record(TaskContactRecord, model) for model in models]

    def list_calls(
        self, task_id=None, *, status=None, result_code=None, contact_id=None,
        after=None, limit=50, tenant_id=None,
    ):
        statement = select(OutboundCallModel)
        if tenant_id is not None:
            statement = statement.where(OutboundCallModel.tenant_id == tenant_id)
        if task_id:
            statement = statement.where(OutboundCallModel.task_id == task_id)
        if status:
            statement = statement.where(OutboundCallModel.status == status)
        if result_code:
            statement = statement.where(OutboundCallModel.result_code == result_code)
        if contact_id:
            statement = statement.where(OutboundCallModel.contact_id == contact_id)
        if after:
            created_at, call_id = after
            statement = statement.where(or_(
                OutboundCallModel.created_at > created_at,
                (OutboundCallModel.created_at == created_at) & (OutboundCallModel.id > call_id),
            ))
        models = self.session.execute(
            statement.order_by(OutboundCallModel.created_at, OutboundCallModel.id).limit(limit + 1)
        ).scalars().all()
        return [_to_record(OutboundCallRecord, model) for model in models]

    def browse_calls(
        self, *, call_id=None, task_id=None, status=None, result_code=None,
        start_at=None, end_at=None, after=None, limit=50, tenant_id=None,
    ):
        statement = select(OutboundCallModel).join(
            OutboundTaskModel,
            OutboundCallModel.task_id == OutboundTaskModel.id,
        ).where(OutboundTaskModel.origin == "outbound")
        if tenant_id is not None:
            statement = statement.where(
                OutboundCallModel.tenant_id == tenant_id,
                OutboundTaskModel.tenant_id == tenant_id,
            )
        if call_id:
            statement = statement.where(OutboundCallModel.id == call_id.strip())
        if task_id:
            statement = statement.where(OutboundCallModel.task_id == task_id)
        if status:
            statement = statement.where(OutboundCallModel.status == status)
        if result_code:
            statement = statement.where(OutboundCallModel.result_code == result_code)
        if start_at:
            statement = statement.where(OutboundCallModel.created_at >= start_at)
        if end_at:
            statement = statement.where(OutboundCallModel.created_at < end_at)
        if after:
            created_at, row_id = after
            statement = statement.where(or_(
                OutboundCallModel.created_at < created_at,
                (OutboundCallModel.created_at == created_at) & (OutboundCallModel.id < row_id),
            ))
        models = self.session.execute(
            statement.order_by(
                OutboundCallModel.created_at.desc(), OutboundCallModel.id.desc()
            ).limit(limit + 1)
        ).scalars().all()
        return [_to_record(OutboundCallRecord, model) for model in models]

    def task_summaries(self, task_ids, tenant_id=None):
        ids = list(set(task_ids))
        if not ids:
            return {}
        statement = select(
            OutboundTaskModel.id, OutboundTaskModel.name, OutboundTaskModel.customer_task_id
        ).where(OutboundTaskModel.id.in_(ids))
        if tenant_id is not None:
            statement = statement.where(OutboundTaskModel.tenant_id == tenant_id)
        rows = self.session.execute(statement).all()
        return {
            task_id: {"task_name": name, "customer_task_id": customer_task_id}
            for task_id, name, customer_task_id in rows
        }

    def call_history_for_contacts(self, contact_ids, tenant_id=None):
        if not contact_ids:
            return {}
        statement = select(OutboundCallModel).where(
            OutboundCallModel.contact_id.in_(contact_ids)
        )
        if tenant_id is not None:
            statement = statement.where(OutboundCallModel.tenant_id == tenant_id)
        models = self.session.execute(
            statement.order_by(OutboundCallModel.contact_id, OutboundCallModel.call_no)
        ).scalars().all()
        result = {
            contact_id: {"call_count": 0, "last_call_id": None} for contact_id in contact_ids
        }
        for model in models:
            item = result[model.contact_id]
            item["last_call_id"] = model.id
            if model.dial_requested_at is not None:
                item["call_count"] += 1
        return result

    def list_cancellable_contacts(self, task_id, tenant_id=None):
        terminal = [status.value for status in TERMINAL_CONTACT_STATUSES]
        statement = select(TaskContactModel).where(
            TaskContactModel.task_id == task_id,
            TaskContactModel.status.not_in(terminal),
        )
        if tenant_id is not None:
            statement = statement.where(TaskContactModel.tenant_id == tenant_id)
        models = self.session.execute(statement).scalars().all()
        return [_to_record(TaskContactRecord, model) for model in models]

    def list_webhook_deliveries(self, task_id, tenant_id=None):
        statement = select(WebhookDeliveryModel).where(WebhookDeliveryModel.task_id == task_id)
        if tenant_id is not None:
            statement = statement.where(WebhookDeliveryModel.tenant_id == tenant_id)
        models = self.session.execute(
            statement.order_by(WebhookDeliveryModel.created_at, WebhookDeliveryModel.id)
        ).scalars().all()
        return [_to_record(WebhookDeliveryRecord, model) for model in models]

    def list_draft_mock_tasks(self):
        models = self.session.execute(
            select(OutboundTaskModel).where(
                OutboundTaskModel.origin == "mock_call",
                OutboundTaskModel.status == "draft",
            )
        ).scalars().all()
        return [_to_record(OutboundTaskRecord, model) for model in models]
