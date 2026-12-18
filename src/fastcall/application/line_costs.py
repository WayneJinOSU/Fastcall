import datetime
import hashlib
import logging

from fastcall.application.pagination import decode_cursor, encode_cursor
from fastcall.application.ports import AuditEntry
from fastcall.domain.line_costs import (
    FORMULA_VERSION, MATCHER_VERSION, calculate_line_cost, select_supplier_cost_rate,
    validate_cost_rule,
)
from fastcall.domain.phone_numbers import normalize_e164
from fastcall.infrastructure.line_cost_repository import FINAL_CALL_STATUSES
from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.domain.errors import RobotConfigError


logger = logging.getLogger(__name__)


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def supplier_rate_view(rate):
    return {
        "rate_version_id": rate.id,
        "trunk_id": rate.trunk_id,
        "country_code": rate.country_code,
        "number_type": rate.number_type,
        "destination_prefix": rate.destination_prefix,
        "currency": rate.currency,
        "unit_cost_per_minute": str(rate.unit_cost_per_minute),
        "connection_fee": str(rate.connection_fee),
        "minimum_billable_seconds": rate.minimum_billable_seconds,
        "billing_increment_seconds": rate.billing_increment_seconds,
        "effective_from": rate.effective_from.isoformat() + "Z",
        "effective_to": rate.effective_to.isoformat() + "Z" if rate.effective_to else None,
        "revision": rate.revision,
    }


def estimate_view(estimate):
    return {
        "call_id": estimate.call_id,
        "billing_period": estimate.billing_period,
        "trunk_id": estimate.trunk_id,
        "status": estimate.status,
        "reason_code": estimate.reason_code,
        "next_attempt_at": estimate.next_attempt_at.isoformat() + "Z" if estimate.next_attempt_at else None,
        "state_version": estimate.state_version,
        "source_fact_version": estimate.source_fact_version,
        "fact_hash": estimate.fact_hash,
        "input_hash": estimate.input_hash,
        "rate_version_id": estimate.rate_version_id,
        "rate_revision": estimate.rate_revision,
        "rate_effective_from": estimate.rate_effective_from.isoformat() + "Z" if estimate.rate_effective_from else None,
        "rate_effective_to": estimate.rate_effective_to.isoformat() + "Z" if estimate.rate_effective_to else None,
        "country_code": estimate.country_code,
        "number_type": estimate.number_type,
        "matched_prefix": estimate.matched_prefix,
        "actual_seconds": estimate.actual_seconds,
        "charged_seconds": estimate.charged_seconds,
        "unit_cost_per_minute": str(estimate.unit_cost_per_minute) if estimate.unit_cost_per_minute is not None else None,
        "connection_fee": str(estimate.connection_fee) if estimate.connection_fee is not None else None,
        "minimum_billable_seconds": estimate.minimum_billable_seconds,
        "billing_increment_seconds": estimate.billing_increment_seconds,
        "currency": estimate.currency,
        "duration_microseconds": estimate.duration_microseconds,
        "unrounded_amount": str(estimate.unrounded_amount) if estimate.unrounded_amount is not None else None,
        "amount": str(estimate.amount) if estimate.amount is not None else None,
        "formula_version": estimate.formula_version,
        "matcher_version": estimate.matcher_version,
        "revision": estimate.revision,
        "calculation_source": estimate.calculation_source,
        "calculated_at": estimate.calculated_at.isoformat() + "Z" if estimate.calculated_at else None,
    }


def _audit(uow, actor, action, object_id, detail, object_type):
    uow.audits.append(AuditEntry(
        id=new_id("audit"), actor=actor, action=action, object_type=object_type,
        object_id=object_id, app_version_id=None, config_hash=None,
        detail_json=detail, created_at=utcnow(),
    ))


class SupplierCostRateService:
    def __init__(self, uow, clock=utcnow):
        self.uow = uow
        self.clock = clock

    def list_rates(self, scope, trunk_id=None):
        return [
            supplier_rate_view(rate)
            for rate in self.uow.line_costs.list_rates(scope.organization_id, trunk_id)
        ]

    def create_rate(self, scope, payload, actor):
        validate_cost_rule(
            payload["minimum_billable_seconds"], payload["billing_increment_seconds"],
            payload["unit_cost_per_minute"], payload.get("connection_fee", 0),
        )
        trunk = self.uow.line_costs.trunk_for_update(payload["trunk_id"], scope.organization_id)
        if trunk is None:
            raise RobotConfigError("TRUNK_NOT_FOUND", "Trunk not found")
        if self.uow.line_costs.list_overlapping_rates(
            scope.organization_id, trunk.id, payload["destination_prefix"], payload["number_type"],
            payload["effective_from"], payload.get("effective_to"),
        ):
            raise RobotConfigError("SUPPLIER_COST_RATE_OVERLAP", "Supplier cost rate intervals overlap")
        rate = self.uow.line_costs.create_rate(
            id=new_id("costrate"), organization_id=scope.organization_id, trunk_id=trunk.id,
            country_code=payload["country_code"], number_type=payload["number_type"],
            destination_prefix=payload["destination_prefix"], currency=payload["currency"],
            unit_cost_per_minute=payload["unit_cost_per_minute"],
            connection_fee=payload.get("connection_fee", 0),
            minimum_billable_seconds=payload["minimum_billable_seconds"],
            billing_increment_seconds=payload["billing_increment_seconds"],
            effective_from=payload["effective_from"], effective_to=payload.get("effective_to"),
            created_by=actor, created_at=self.clock(), revision=1,
        )
        _audit(self.uow, actor, "supplier_cost_rate.create", rate.id, supplier_rate_view(rate), "supplier_cost_rate")
        self.uow.commit()
        return supplier_rate_view(rate)

    def close_rate(self, scope, rate_id, actor):
        rate = self.uow.line_costs.rate_for_update(rate_id, scope.organization_id)
        if rate is None:
            raise RobotConfigError("SUPPLIER_COST_RATE_NOT_FOUND", "Supplier cost rate not found")
        self.uow.line_costs.trunk_for_update(rate.trunk_id, scope.organization_id)
        if rate.effective_to is None:
            rate.effective_to = max(self.clock(), rate.effective_from)
            rate.revision += 1
            _audit(self.uow, actor, "supplier_cost_rate.close", rate.id, supplier_rate_view(rate), "supplier_cost_rate")
        self.uow.commit()
        return supplier_rate_view(rate)


class LineCostEstimateService:
    def __init__(self, uow_factory, secret_codec, clock=utcnow):
        self.uow_factory = uow_factory
        self.secret_codec = secret_codec
        self.clock = clock
        self._cursor = None

    def list_estimates(self, uow, scope, period=None, cursor=None, limit=50):
        filters = {"resource": "line_cost_estimates", "scope": f"tenant:{scope.tenant_id}", "period": period or ""}
        after = decode_cursor(cursor, filters)
        if after is not None and (not isinstance(after[0], str) or not after[0]):
            raise RobotConfigError("INVALID_CURSOR", "Invalid line cost estimate cursor")
        items = uow.line_costs.list_estimates(
            scope.organization_id, scope.tenant_id, period, after[0] if after else None, limit,
        )
        page = items[:limit]
        return {
            "items": [estimate_view(item) for item in page],
            "total": uow.line_costs.count_estimates(scope.organization_id, scope.tenant_id, period),
            "next_cursor": encode_cursor(filters, [page[-1].call_id]) if len(items) > limit and page else None,
        }

    def recalculate(self, uow, scope, call_id, expected_revision, reason, actor):
        if not reason:
            raise RobotConfigError("LINE_COST_REASON_REQUIRED", "A recalculation reason is required")
        return self._estimate_call(
            uow, scope, call_id, actor=actor, reason=reason,
            expected_revision=expected_revision, command_id=new_id("linecostcmd"),
        )

    def process_pending(self, limit=50):
        now = self.clock()
        uow = self.uow_factory()
        try:
            enabled_at = uow.line_costs.estimation_enabled_at(now)
            call_ids = uow.line_costs.list_pending_call_ids(now, enabled_at, self._cursor, limit)
            uow.commit()
        finally:
            uow.close()
        calculated = 0
        for call_id in call_ids:
            uow = self.uow_factory()
            try:
                charge = uow.billing.charge(call_id)
                if charge is not None:
                    from fastcall_core.domain.tenancy import TenantScope
                    scope = TenantScope(charge.organization_id, charge.tenant_id)
                    self._estimate_call(uow, scope, call_id, actor="system", reason="automatic estimation")
                    calculated += 1
            except Exception:
                uow.rollback()
                logger.exception("Line cost estimation failed call_id=%s", call_id)
                self._record_temporary_failure(uow, call_id)
            finally:
                uow.close()
        self._cursor = call_ids[-1] if len(call_ids) == limit else None
        return calculated

    def _record_temporary_failure(self, uow, call_id):
        try:
            charge = uow.billing.charge_for_update(call_id)
            call = uow.calls.get(call_id)
            if charge is None or call is None:
                return
            estimate = uow.line_costs.estimate_for_update(call_id)
            if estimate is None:
                estimate = uow.line_costs.create_estimate(
                    call_id=call_id, organization_id=charge.organization_id,
                    tenant_id=charge.tenant_id, billing_period=charge.billing_period,
                    trunk_id=call.trunk_id, status="fact_pending", retry_count=0,
                    state_version=0, source_fact_version=0, revision=0,
                    created_at=self.clock(), updated_at=self.clock(),
                )
            if estimate.status != "estimated":
                estimate.billing_period = charge.billing_period
                fact_hash = _hash(
                    f"{call.communication_channel_uuid}|{call.communication_started_at}|"
                    f"{call.communication_ended_at}|{call.communication_fact_status}|{call.ringing_at}"
                )
                self._retry(uow, estimate, call, fact_hash, "fact_pending", "ESTIMATION_TEMPORARY_ERROR")
        except Exception:
            uow.rollback()
            logger.exception("Line cost failure state persistence failed call_id=%s", call_id)

    def _estimate_call(self, uow, scope, call_id, actor, reason, expected_revision=None, command_id=None):
        charge = uow.billing.charge_for_update(call_id, scope.organization_id, scope.tenant_id)
        call = uow.calls.get(call_id)
        if charge is None or not charge.billing_eligible or call is None:
            raise RobotConfigError("LINE_COST_CALL_NOT_FOUND", "Eligible billing Call not found")
        if charge.organization_id != scope.organization_id or charge.tenant_id != scope.tenant_id:
            raise RobotConfigError("LINE_COST_SCOPE_MISMATCH", "Charge and billing scope do not match")
        if call.organization_id != scope.organization_id or call.tenant_id != scope.tenant_id:
            raise RobotConfigError("LINE_COST_SCOPE_MISMATCH", "Call and billing scope do not match")
        estimate = uow.line_costs.estimate_for_update(call_id)
        if estimate is None:
            estimate = uow.line_costs.create_estimate(
                call_id=call_id, organization_id=scope.organization_id, tenant_id=scope.tenant_id,
                billing_period=charge.billing_period, trunk_id=call.trunk_id,
                status="fact_pending", reason_code=None, retry_count=0, next_attempt_at=None,
                state_version=0, source_fact_version=0, revision=0,
                created_at=self.clock(), updated_at=self.clock(),
            )
        if expected_revision is not None and estimate.revision != expected_revision:
            raise RobotConfigError("LINE_COST_REVISION_CONFLICT", "Line cost estimate revision changed")
        if actor != "system" and call.status not in FINAL_CALL_STATUSES:
            raise RobotConfigError("LINE_COST_CALL_NOT_FINAL", "Only terminal Calls can be recalculated")
        old = estimate_view(estimate)
        estimate.billing_period = charge.billing_period
        fact_hash = _hash(
            f"{call.communication_channel_uuid}|{call.communication_started_at}|"
            f"{call.communication_ended_at}|{call.communication_fact_status}|{call.ringing_at}"
        )
        if (
            actor == "system" and estimate.status in ("estimated", "stale")
            and estimate.fact_hash and estimate.fact_hash != fact_hash
        ):
            estimate.status = "stale"
            estimate.reason_code = "COMMUNICATION_FACT_CHANGED"
            estimate.source_fact_version = call.communication_fact_version
            estimate.fact_hash = fact_hash
            estimate.next_attempt_at = None
            estimate.state_version += 1
            estimate.updated_at = self.clock()
            uow.commit()
            return estimate_view(estimate)
        if actor == "system" and estimate.status == "estimated":
            estimate.billing_period = charge.billing_period
            estimate.source_fact_version = call.communication_fact_version
            estimate.fact_hash = fact_hash
            estimate.next_attempt_at = None
            estimate.state_version += 1
            estimate.updated_at = self.clock()
            uow.commit()
            return estimate_view(estimate)
        if actor == "system" and estimate.status in ("stale", "exception"):
            return estimate_view(estimate)
        if call.status not in FINAL_CALL_STATUSES:
            return self._pending(uow, estimate, call, fact_hash, "CALL_NOT_FINAL", actor)
        if call.communication_fact_status == "exception":
            return self._exception(uow, estimate, call, fact_hash, "COMMUNICATION_FACT_CONFLICT", actor)
        line_attempt = any((
            getattr(call, "line_attempt_at", None), call.ringing_at, call.answered_at,
            call.communication_started_at, call.communication_channel_uuid,
        ))
        if not line_attempt:
            if call.status == "unknown" or call.dial_requested_at is not None:
                return self._pending(uow, estimate, call, fact_hash, "LINE_ATTEMPT_REQUIRED", actor)
            return self._not_applicable(uow, estimate, call, fact_hash, actor)
        if call.communication_started_at is None:
            if (
                charge.reason_code == "UNANSWERED"
                and getattr(call, "unanswered_confirmed_at", None) is not None
                and call.answered_at is None
            ):
                return self._unanswered(uow, estimate, call, charge, fact_hash, actor, reason, old, command_id)
            return self._pending(uow, estimate, call, fact_hash, "ANSWER_FACT_REQUIRED", actor)
        if call.communication_fact_status != "ready" or call.communication_ended_at is None:
            return self._pending(uow, estimate, call, fact_hash, "COMMUNICATION_END_REQUIRED", actor)
        duration = call.communication_ended_at - call.communication_started_at
        duration_microseconds = duration.days * 86_400_000_000 + duration.seconds * 1_000_000 + duration.microseconds
        if duration_microseconds < 0:
            return self._exception(uow, estimate, call, fact_hash, "COMMUNICATION_TIME_INVALID", actor)
        if not call.trunk_id:
            return self._rate_required(uow, estimate, call, fact_hash, "TRUNK_REQUIRED", actor)
        trunk = uow.line_costs.trunk_for_update(call.trunk_id, scope.organization_id)
        if trunk is None:
            return self._exception(uow, estimate, call, fact_hash, "TRUNK_SCOPE_MISMATCH", actor)
        destination = normalize_e164(self.secret_codec.decrypt(
            charge.destination_ciphertext, charge.destination_key_version
        ), "1")
        rates = uow.line_costs.list_rates(scope.organization_id, call.trunk_id, call.communication_started_at)
        try:
            rate = select_supplier_cost_rate(rates, destination, call.communication_started_at)
        except RobotConfigError as error:
            if error.code == "SUPPLIER_COST_RATE_AMBIGUOUS":
                return self._exception(uow, estimate, call, fact_hash, error.code, actor)
            return self._rate_required(uow, estimate, call, fact_hash, error.code, actor)
        values = calculate_line_cost(rate, duration_microseconds)
        input_hash = _hash(
            f"{fact_hash}|{call.trunk_id}|{rate.id}|{rate.revision}|{FORMULA_VERSION}|{MATCHER_VERSION}"
        )
        return self._succeed(
            uow, estimate, call, charge, fact_hash, input_hash, actor, reason, old, command_id,
            rate=rate, duration_microseconds=duration_microseconds, **values,
        )

    def _pending(self, uow, estimate, call, fact_hash, reason, actor):
        return self._retry(uow, estimate, call, fact_hash, "fact_pending", reason, actor)

    def _rate_required(self, uow, estimate, call, fact_hash, reason, actor):
        return self._retry(uow, estimate, call, fact_hash, "rate_required", reason, actor)

    def _retry(self, uow, estimate, call, fact_hash, status, reason, actor="system"):
        if actor != "system" and estimate.status == "stale":
            raise RobotConfigError(
                "LINE_COST_RECALCULATION_INCOMPLETE",
                "The stale estimate requires complete facts and a supplier cost rate",
            )
        estimate.status = status
        estimate.reason_code = reason
        estimate.retry_count += 1
        delay = min(300, 2 ** min(estimate.retry_count, 8)) + int(_hash(call.id)[:4], 16) % 30
        estimate.next_attempt_at = self.clock() + datetime.timedelta(seconds=delay)
        estimate.source_fact_version = call.communication_fact_version
        estimate.fact_hash = fact_hash
        estimate.state_version += 1
        estimate.updated_at = self.clock()
        uow.commit()
        return estimate_view(estimate)

    def _exception(self, uow, estimate, call, fact_hash, reason, actor="system"):
        if actor != "system" and estimate.status == "stale":
            raise RobotConfigError(
                "LINE_COST_RECALCULATION_INCOMPLETE",
                "The stale estimate requires complete facts and a supplier cost rate",
            )
        estimate.status = "exception"
        estimate.reason_code = reason
        estimate.next_attempt_at = None
        estimate.source_fact_version = call.communication_fact_version
        estimate.fact_hash = fact_hash
        estimate.state_version += 1
        estimate.updated_at = self.clock()
        uow.commit()
        return estimate_view(estimate)

    def _not_applicable(self, uow, estimate, call, fact_hash, actor="system"):
        if actor != "system" and estimate.status == "stale":
            raise RobotConfigError(
                "LINE_COST_RECALCULATION_INCOMPLETE",
                "The stale estimate requires complete facts and a supplier cost rate",
            )
        estimate.status = "not_applicable"
        estimate.reason_code = "LINE_ATTEMPT_NOT_FOUND"
        estimate.next_attempt_at = None
        estimate.source_fact_version = call.communication_fact_version
        estimate.fact_hash = fact_hash
        estimate.state_version += 1
        estimate.updated_at = self.clock()
        uow.commit()
        return estimate_view(estimate)

    def _unanswered(self, uow, estimate, call, charge, fact_hash, actor, reason, old, command_id):
        return self._succeed(
            uow, estimate, call, charge, fact_hash, _hash(f"{fact_hash}|unanswered"),
            actor, reason, old, command_id, rate=None, duration_microseconds=None,
            actual_seconds=0, charged_seconds=0, unrounded_amount=0, amount=0,
        )

    def _succeed(
        self, uow, estimate, call, charge, fact_hash, input_hash, actor, reason, old, command_id,
        rate, duration_microseconds, actual_seconds, charged_seconds, unrounded_amount, amount,
    ):
        estimate.status = "estimated"
        estimate.reason_code = None
        estimate.next_attempt_at = None
        estimate.billing_period = charge.billing_period
        estimate.trunk_id = call.trunk_id
        estimate.source_fact_version = call.communication_fact_version
        estimate.fact_hash = fact_hash
        estimate.input_hash = input_hash
        estimate.rate_version_id = rate.id if rate else None
        estimate.rate_revision = rate.revision if rate else None
        estimate.rate_effective_from = rate.effective_from if rate else None
        estimate.rate_effective_to = rate.effective_to if rate else None
        estimate.country_code = rate.country_code if rate else None
        estimate.number_type = rate.number_type if rate else None
        estimate.matched_prefix = rate.destination_prefix if rate else None
        estimate.duration_microseconds = duration_microseconds
        estimate.actual_seconds = actual_seconds
        estimate.charged_seconds = charged_seconds
        estimate.unit_cost_per_minute = rate.unit_cost_per_minute if rate else None
        estimate.connection_fee = rate.connection_fee if rate else None
        estimate.minimum_billable_seconds = rate.minimum_billable_seconds if rate else None
        estimate.billing_increment_seconds = rate.billing_increment_seconds if rate else None
        estimate.currency = rate.currency if rate else None
        estimate.unrounded_amount = unrounded_amount
        estimate.amount = amount
        estimate.formula_version = FORMULA_VERSION
        estimate.matcher_version = MATCHER_VERSION
        estimate.reporting_amount = None
        estimate.reporting_currency = None
        estimate.fx_rate_id = None
        estimate.revision = estimate.revision + 1 if actor != "system" else max(1, estimate.revision)
        estimate.calculation_source = "owner" if actor != "system" else "auto"
        estimate.calculated_at = self.clock()
        estimate.state_version += 1
        estimate.updated_at = self.clock()
        if actor != "system":
            _audit(uow, actor, "line_cost_estimate.recalculate", call.id, {
                "reason": reason, "command_id": command_id, "old": old, "new": estimate_view(estimate),
            }, "call_line_cost_estimate")
        uow.commit()
        return estimate_view(estimate)
