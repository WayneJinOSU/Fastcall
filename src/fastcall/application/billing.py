import logging

from fastcall.application.pagination import decode_cursor, encode_cursor
from fastcall.domain.billing import ROUNDING_MODE, amount_minor, billing_period, select_rate
from fastcall.domain.phone_numbers import normalize_e164
from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.domain.errors import RobotConfigError


logger = logging.getLogger(__name__)
BILLING_FINAL_STATUSES = {"succeeded", "failed", "cancelled", "unknown"}


def rate_view(rate):
    return {
        "rate_id": rate.id,
        "country_code": rate.country_code,
        "number_type": rate.number_type,
        "destination_prefix": rate.destination_prefix,
        "currency": rate.currency,
        "unit_price_per_minute": str(rate.unit_price_per_minute),
        "connection_fee": str(rate.connection_fee),
        "effective_from": rate.effective_from.isoformat() + "Z",
        "effective_to": rate.effective_to.isoformat() + "Z" if rate.effective_to else None,
        "revision": rate.revision,
    }


def charge_view(charge):
    return {
        "call_id": charge.call_id,
        "billing_period": charge.billing_period,
        "status": charge.status,
        "reason_code": charge.reason_code,
        "communication_started_at": (
            charge.communication_started_at.isoformat() + "Z"
            if charge.communication_started_at else None
        ),
        "communication_ended_at": (
            charge.communication_ended_at.isoformat() + "Z"
            if charge.communication_ended_at else None
        ),
        "billable_seconds": charge.billable_seconds,
        "billable_minutes": (
            charge.billable_seconds / 60 if charge.billable_seconds is not None else None
        ),
        "country_code": charge.country_code,
        "number_type": charge.number_type,
        "unit_price_per_minute": (
            str(charge.unit_price_per_minute)
            if charge.unit_price_per_minute is not None else None
        ),
        "connection_fee": str(charge.connection_fee) if charge.connection_fee is not None else None,
        "currency": charge.currency,
        "amount_minor": charge.amount_minor,
        "charge_revision": charge.charge_revision,
    }


class BillingRateService:
    def __init__(self, uow, secret_codec=None, clock=utcnow):
        self.uow = uow
        self.secret_codec = secret_codec
        self.clock = clock

    def create_rate(self, scope, tenant_id, payload, actor):
        tenant = self.uow.billing.tenant_for_update(tenant_id, scope.organization_id)
        if tenant is None:
            raise RobotConfigError("TENANT_NOT_FOUND", "Tenant not found")
        if tenant.billing_started_at is not None:
            if payload["currency"] != tenant.billing_currency:
                raise RobotConfigError(
                    "BILLING_CURRENCY_MISMATCH", "Rate currency must match the Tenant billing currency"
                )
            if payload["timezone"] != tenant.billing_timezone:
                raise RobotConfigError(
                    "BILLING_TIMEZONE_LOCKED", "Billing timezone cannot change after billing starts"
                )
        if self.uow.billing.list_overlapping_rates(
            scope.organization_id, tenant_id, payload["destination_prefix"],
            payload["number_type"], payload["effective_from"], payload.get("effective_to"),
        ):
            raise RobotConfigError(
                "BILLING_RATE_OVERLAP", "Billing rate effective intervals overlap"
            )
        now = self.clock()
        first_rate = tenant.billing_started_at is None
        if first_rate:
            tenant.billing_currency = payload["currency"]
            tenant.billing_timezone = payload["timezone"]
            tenant.billing_started_at = max(now, payload["effective_from"])
        rate = self.uow.billing.create_rate(
            id=new_id("rate"), organization_id=scope.organization_id, tenant_id=tenant_id,
            country_code=payload["country_code"], number_type=payload["number_type"],
            destination_prefix=payload["destination_prefix"], currency=payload["currency"],
            unit_price_per_minute=payload["unit_price_per_minute"],
            connection_fee=payload.get("connection_fee", 0),
            effective_from=payload["effective_from"], effective_to=payload.get("effective_to"),
            created_by=actor, created_at=now, revision=1,
        )
        if first_rate:
            self._create_active_contexts(scope, now)
        self.uow.commit()
        return rate_view(rate)

    def _create_active_contexts(self, scope, now):
        calls = self.uow.billing.list_active_calls_without_charge(
            scope.organization_id, scope.tenant_id
        )
        coordinator = BillingCoordinator(lambda: self.uow, self.secret_codec, clock=lambda: now)
        for call in calls:
            task = self.uow.tasks.get(call.task_id, scope.tenant_id)
            if task is None:
                raise RobotConfigError(
                    "BILLING_RESERVATION_INCOMPLETE", "Reserved Call billing context is incomplete"
                )
            if task.origin == "mock_call":
                continue
            contact = self.uow.contacts.get(call.contact_id, scope.tenant_id)
            if contact is None or self.secret_codec is None:
                raise RobotConfigError(
                    "BILLING_RESERVATION_INCOMPLETE", "Reserved Call billing context is incomplete"
                )
            phone = self.secret_codec.decrypt(
                contact.phone_ciphertext, contact.encryption_key_version
            )
            coordinator.create_context(self.uow, call, task, phone, now)

    def close_rate(self, scope, tenant_id, rate_id):
        rate = self.uow.billing.rate_for_update(rate_id, scope.organization_id, tenant_id)
        if rate is None:
            raise RobotConfigError("BILLING_RATE_NOT_FOUND", "Billing rate not found")
        if rate.effective_to is None:
            rate.effective_to = max(self.clock(), rate.effective_from)
            rate.revision += 1
        self.uow.commit()
        return rate_view(rate)

    def list_rates(self, scope, tenant_id):
        return [
            rate_view(rate)
            for rate in self.uow.billing.list_rates(
                scope.organization_id, tenant_id, self.clock()
            )
        ]


class BillingQueryService:
    def __init__(self, uow):
        self.uow = uow

    def list_charges(self, scope, period=None, cursor=None, before_cursor=None, limit=50):
        filters = {
            "resource": "call_charges",
            "scope": f"tenant:{scope.tenant_id}",
            "period": period or "",
        }
        after = decode_cursor(cursor, filters)
        before = decode_cursor(before_cursor, filters)
        if after is not None and before is not None:
            raise RobotConfigError("INVALID_CURSOR", "Only one pagination direction is allowed")
        for position in (after, before):
            if position is not None and (not isinstance(position[0], str) or not position[0]):
                raise RobotConfigError("INVALID_CURSOR", "Invalid charge cursor")
        items = self.uow.billing.list_charges(
            scope.organization_id, scope.tenant_id, period,
            after[0] if after else None, before[0] if before else None, limit,
        )
        has_more = len(items) > limit
        if before:
            page = list(reversed(items[:limit]))
        else:
            page = items[:limit]
        next_cursor = None
        previous_cursor = None
        if before:
            next_cursor = encode_cursor(filters, [page[-1].call_id]) if page else None
            previous_cursor = encode_cursor(filters, [page[0].call_id]) if has_more and page else (
                encode_cursor(filters, [before[0]]) if not page else None
            )
        else:
            next_cursor = encode_cursor(filters, [page[-1].call_id]) if has_more and page else None
            previous_cursor = encode_cursor(filters, [page[0].call_id]) if after and page else None
        return {
            "items": [charge_view(item) for item in page],
            "total": self.uow.billing.count_charges(scope.organization_id, scope.tenant_id, period),
            "next_cursor": next_cursor,
            "previous_cursor": previous_cursor,
        }

    def summary(self, scope, period):
        result = self.uow.billing.summary(scope.organization_id, scope.tenant_id, period)
        tenant = self.uow.billing.tenant(scope.tenant_id, scope.organization_id)
        result["period"] = period
        result["billable_minutes"] = result["billable_seconds"] / 60
        result["currency"] = tenant.billing_currency if tenant else None
        return result


class BillingCoordinator:
    def __init__(self, uow_factory, secret_codec, clock=utcnow):
        self.uow_factory = uow_factory
        self.secret_codec = secret_codec
        self.clock = clock
        self._cursor = None
        self._fact_cursor = None

    def create_context(self, uow, call, task, phone, now=None):
        if task.origin == "mock_call":
            return False
        tenant = uow.billing.tenant_for_update(call.tenant_id, call.organization_id)
        if tenant is None or tenant.billing_started_at is None:
            return False
        if not tenant.billing_currency or not tenant.billing_timezone:
            raise RobotConfigError(
                "BILLING_TENANT_INCOMPLETE", "Tenant billing currency and timezone are required"
            )
        now = now or self.clock()
        uow.billing.create_charge(
            call_id=call.id, organization_id=call.organization_id, tenant_id=call.tenant_id,
            billing_period=billing_period(call.created_at, tenant.billing_timezone), billing_eligible=True,
            eligibility_source="dial_reservation",
            destination_ciphertext=self.secret_codec.encrypt(
                normalize_e164(phone, task.default_country_code)
            ),
            destination_key_version=self.secret_codec.active_version,
            status="in_progress", reason_code=None,
            communication_started_at=None, communication_ended_at=None,
            billable_seconds=None, source_fact_version=0,
            rate_id=None, country_code=None, number_type=None, matched_prefix=None,
            unit_price_per_minute=None, connection_fee=None, currency=None, rounding_mode=None,
            amount_minor=None, reporting_amount=None, reporting_currency=None,
            fx_rate_id=None, charge_revision=1, calculated_at=None,
            created_at=now, updated_at=now,
        )
        return True

    def recalculate(self, uow, scope, call_id):
        charge = uow.billing.charge(call_id, scope.organization_id, scope.tenant_id)
        call = uow.calls.get(call_id)
        if charge is None:
            raise RobotConfigError("BILLING_CHARGE_NOT_FOUND", "Billing charge not found")
        if call is None or call.status not in BILLING_FINAL_STATUSES:
            raise RobotConfigError(
                "BILLING_CALL_NOT_FINAL", "Only terminal or unknown Calls can be recalculated"
            )
        charge.status = "fact_pending"
        charge.reason_code = "OWNER_RECALCULATION"
        charge.reporting_amount = None
        charge.reporting_currency = None
        charge.fx_rate_id = None
        charge.calculated_at = None
        uow.commit()
        target_uow = self.uow_factory()
        try:
            self._rate_call(target_uow, call_id)
            refreshed = target_uow.billing.charge(call_id, scope.organization_id, scope.tenant_id)
            if refreshed.status == "priced":
                refreshed.charge_revision += 1
                target_uow.commit()
            return refreshed
        finally:
            target_uow.close()

    def process_pending(self, limit=50):
        uow = self.uow_factory()
        try:
            call_ids = uow.billing.list_pending_call_ids(after_id=self._cursor, limit=limit)
            fact_call_ids = uow.billing.list_fact_changed_call_ids(
                after_id=self._fact_cursor, limit=limit
            )
        finally:
            uow.close()
        priced = 0
        for call_id in [*call_ids, *fact_call_ids]:
            uow = self.uow_factory()
            try:
                if self._rate_call(uow, call_id):
                    priced += 1
            except Exception:
                uow.rollback()
                logger.exception("Call billing failed call_id=%s", call_id)
            finally:
                uow.close()
        self._cursor = call_ids[-1] if len(call_ids) == limit else None
        self._fact_cursor = fact_call_ids[-1] if len(fact_call_ids) == limit else None
        return priced

    def _rate_call(self, uow, call_id):
        charge = uow.billing.charge_for_update(call_id)
        if charge is None or not charge.billing_eligible:
            return False
        call = uow.calls.get(call_id)
        if call is None:
            return False
        if call.status not in BILLING_FINAL_STATUSES:
            if charge.status != "in_progress":
                charge.status = "in_progress"
                charge.updated_at = self.clock()
                uow.commit()
            return False
        if charge.status in {"priced", "not_billable"}:
            if charge.source_fact_version == call.communication_fact_version:
                return False
            if (
                call.communication_fact_status == "ready"
                and charge.communication_started_at == call.communication_started_at
                and charge.communication_ended_at == call.communication_ended_at
                and charge.communication_channel_uuid == call.communication_channel_uuid
            ):
                charge.source_fact_version = call.communication_fact_version
                charge.updated_at = self.clock()
                uow.commit()
                return False
            if charge.status == "not_billable":
                charge.status = "fact_pending"
                charge.reason_code = None
                charge.calculated_at = None
            else:
                charge.status = "exception"
                charge.reason_code = "COMMUNICATION_FACT_CHANGED"
                charge.updated_at = self.clock()
                uow.commit()
                return False
        tenant = uow.billing.tenant(charge.tenant_id, charge.organization_id)
        if tenant is None:
            raise RobotConfigError("TENANT_NOT_FOUND", "Tenant not found")
        if call.dial_requested_at is None and call.line_attempt_at is None:
            charge.billing_eligible = False
            charge.billable_seconds = 0
            charge.amount_minor = 0
            charge.currency = tenant.billing_currency
            self._mark(uow, charge, call, "not_billable", "DIAL_NOT_AUTHORIZED")
            return True
        if call.communication_started_at is not None:
            charge.billing_period = billing_period(
                call.communication_started_at, tenant.billing_timezone
            )
            if call.communication_started_at < tenant.billing_started_at:
                self._price_before_start(uow, charge, call, tenant)
                return True
        if call.communication_fact_status == "exception":
            self._mark(uow, charge, call, "exception", "COMMUNICATION_FACT_CONFLICT")
            return False
        if call.communication_started_at is None:
            if call.answered_at is not None or uow.billing.has_processed_answer(call_id):
                self._mark(uow, charge, call, "fact_pending", "ANSWER_FACT_REQUIRED")
            else:
                self._price_unanswered(uow, charge, call)
            return True
        if (
            call.communication_fact_status != "ready"
            or call.communication_ended_at is None
        ):
            self._mark(uow, charge, call, "fact_pending", "COMMUNICATION_END_REQUIRED")
            return False
        seconds = max(
            0, int((call.communication_ended_at - call.communication_started_at).total_seconds())
        )
        if (call.communication_ended_at - call.communication_started_at).total_seconds() % 1:
            seconds += 1
        destination = normalize_e164(self.secret_codec.decrypt(
            charge.destination_ciphertext, charge.destination_key_version
        ), "1")
        rates = uow.billing.list_rates(
            charge.organization_id, charge.tenant_id, call.communication_started_at
        )
        try:
            rate = select_rate(rates, destination, call.communication_started_at)
        except RobotConfigError as error:
            if error.code != "BILLING_RATE_REQUIRED":
                raise
            self._mark(uow, charge, call, "rate_required", "BILLING_RATE_REQUIRED")
            return False
        charge.billable_seconds = seconds
        charge.rate_id = rate.id
        charge.country_code = rate.country_code
        charge.number_type = rate.number_type
        charge.matched_prefix = rate.destination_prefix
        charge.unit_price_per_minute = rate.unit_price_per_minute
        charge.connection_fee = rate.connection_fee
        charge.currency = rate.currency
        charge.rounding_mode = ROUNDING_MODE
        charge.amount_minor = amount_minor(
            rate.unit_price_per_minute, seconds, rate.currency, rate.connection_fee
        )
        charge.status = "priced"
        charge.reason_code = None
        charge.calculated_at = self.clock()
        self._mark(uow, charge, call, "priced", None)
        return True

    def _price_before_start(self, uow, charge, call, tenant):
        charge.billable_seconds = 0
        charge.amount_minor = 0
        charge.currency = tenant.billing_currency
        self._mark(uow, charge, call, "not_billable", "BILLING_NOT_STARTED")

    def _price_unanswered(self, uow, charge, call):
        tenant = uow.billing.tenant(charge.tenant_id, charge.organization_id)
        if charge.billing_period is None:
            charge.billing_period = billing_period(call.created_at, tenant.billing_timezone)
        charge.billable_seconds = 0
        charge.amount_minor = 0
        charge.currency = tenant.billing_currency
        self._mark(uow, charge, call, "priced", "UNANSWERED")

    def _mark(self, uow, charge, call, status, reason_code):
        charge.status = status
        charge.reason_code = reason_code
        charge.communication_started_at = call.communication_started_at
        charge.communication_ended_at = call.communication_ended_at
        charge.communication_channel_uuid = call.communication_channel_uuid
        charge.source_fact_version = call.communication_fact_version
        charge.calculated_at = charge.calculated_at if status == "priced" else None
        charge.updated_at = self.clock()
        uow.commit()
