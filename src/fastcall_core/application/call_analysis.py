from sqlalchemy import select

from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.outbound_orm import CallAnalysisModel, WebhookDeliveryModel


class SaveCallAnalysisUseCase:
    def __init__(self, uow, clock=utcnow):
        self.uow = uow
        self.clock = clock

    def execute(
        self, call_id, business_result, analysis, *, claim_generation,
        analysis_id, version=1, has_valid_dialogue=True, commit=True,
    ):
        call = self.uow.calls.get_for_update(call_id)
        if call is None:
            raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
        if claim_generation != call.claim_generation:
            raise RobotConfigError(
                "STALE_AGENT_SESSION", "Analysis claim generation is stale"
            )
        now = self.clock()
        existing = self.uow.session.execute(
            select(CallAnalysisModel).where(CallAnalysisModel.call_id == call_id)
        ).scalar_one_or_none()
        if existing is not None and (
            existing.analysis_id == analysis_id or version <= existing.version
        ):
            waiting = []
        else:
            self.uow.analysis.upsert(
                existing.id if existing is not None else new_id("analysis"),
                call_id, business_result, analysis, now,
            )
            target = self.uow.session.execute(
                select(CallAnalysisModel).where(CallAnalysisModel.call_id == call_id)
            ).scalar_one()
            target.analysis_id = analysis_id
            target.version = version
            target.claim_generation = claim_generation
            waiting = self.uow.session.query(WebhookDeliveryModel).filter(
                WebhookDeliveryModel.call_id == call_id,
                WebhookDeliveryModel.waiting_analysis.is_(True),
            ).all()
            for delivery in waiting:
                delivery.next_delivery_at = now
                if has_valid_dialogue:
                    delivery.analysis_ready_at = now
                else:
                    delivery.waiting_analysis = False
                    delivery.analysis_status = "not_applicable"
        if commit:
            self.uow.commit()
        return {
            "call_id": call_id, "business_result": business_result,
            "applied_to_webhook": bool(waiting),
        }
