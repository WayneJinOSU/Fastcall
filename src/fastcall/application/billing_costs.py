import hashlib
from datetime import datetime
from decimal import Decimal
from functools import wraps
from zoneinfo import ZoneInfo

from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.domain.errors import RobotConfigError


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _rollback_on_error(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception:
            self.uow.rollback()
            raise
    return wrapper


def _rollback_async_on_error(method):
    @wraps(method)
    async def wrapper(self, *args, **kwargs):
        try:
            return await method(self, *args, **kwargs)
        except Exception:
            self.uow.rollback()
            raise
    return wrapper


def _period_bounds(period, timezone):
    year, month = (int(value) for value in period.split("-"))
    zone = ZoneInfo(timezone)
    start = datetime(year, month, 1, tzinfo=zone)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=zone)
    return (
        start.astimezone(ZoneInfo("UTC")).replace(tzinfo=None),
        end.astimezone(ZoneInfo("UTC")).replace(tzinfo=None),
    )


def cost_view(entry):
    return {
        "entry_id": entry.id,
        "scope_type": entry.scope_type,
        "call_id": entry.call_id,
        "trunk_id": entry.trunk_id,
        "billing_period": entry.billing_period,
        "component": entry.component,
        "basis": entry.basis,
        "amount": str(entry.amount),
        "currency": entry.currency,
        "source": entry.source,
        "source_ref": entry.source_ref,
        "is_complete": entry.is_complete,
        "revision": entry.revision,
    }


class BillingCostService:
    def __init__(self, uow, agent_client=None, clock=utcnow):
        self.uow = uow
        self.agent_client = agent_client
        self.clock = clock

    @_rollback_on_error
    def create_fx(self, scope, payload, actor):
        if payload["base_currency"] == payload["quote_currency"]:
            raise RobotConfigError("BILLING_FX_SAME_CURRENCY", "FX currencies must differ")
        latest = self.uow.billing_costs.latest_fx(
            scope.organization_id, payload["billing_period"],
            payload["base_currency"], payload["quote_currency"],
        )
        rate = self.uow.billing_costs.create_fx(
            id=new_id("fx"), organization_id=scope.organization_id,
            billing_period=payload["billing_period"],
            base_currency=payload["base_currency"], quote_currency=payload["quote_currency"],
            version=(latest.version + 1) if latest else 1,
            rate=payload["rate"], source=payload["source"],
            created_by=actor, created_at=self.clock(),
        )
        self.uow.commit()
        return {
            "fx_rate_id": rate.id, "billing_period": rate.billing_period,
            "base_currency": rate.base_currency, "quote_currency": rate.quote_currency,
            "version": rate.version, "rate": str(rate.rate), "source": rate.source,
        }

    @_rollback_on_error
    def upsert_cost(self, scope, payload, actor, commit=True):
        source_hash = _hash(
            f"{payload['scope_type']}:{payload['component']}:{payload['basis']}:"
            f"{payload.get('trunk_id')}:{payload.get('billing_period')}:"
            f"{payload.get('coverage_start_at')}:{payload.get('coverage_end_at')}:"
            f"{payload['source_ref']}:{payload['amount']}:{payload['currency']}"
        )
        if payload["scope_type"] == "call":
            charge = self.uow.billing.charge(
                payload["call_id"], scope.organization_id, scope.tenant_id
            )
            if charge is None:
                raise RobotConfigError("BILLING_CHARGE_NOT_FOUND", "Billing charge not found")
            key = f"call:{payload['call_id']}:{payload['component']}:{payload['basis']}"
            tenant_id = scope.tenant_id
            period = charge.billing_period
        else:
            if not payload.get("billing_period") or not payload.get("trunk_id"):
                raise RobotConfigError(
                    "BILLING_COST_SCOPE_INVALID", "Trunk and billing period are required"
                )
            key = (
                f"trunk:{payload['trunk_id']}:{payload['billing_period']}:"
                f"{payload['component']}:{payload['basis']}:{source_hash}"
            )
            if payload.get("is_complete"):
                trunk = self.uow.billing_costs.trunk_for_update(
                    payload["trunk_id"], scope.organization_id
                )
                if trunk is None:
                    raise RobotConfigError("TRUNK_NOT_FOUND", "Trunk not found")
            dedicated = self.uow.billing_costs.trunk_tenant_ids(
                payload["trunk_id"], scope.organization_id
            ) == {scope.tenant_id}
            tenant_id = scope.tenant_id if dedicated else None
            period = payload["billing_period"]
            if payload.get("is_complete"):
                if not dedicated:
                    raise RobotConfigError(
                        "BILLING_COST_COVERAGE_INVALID", "Complete coverage requires a dedicated Tenant Trunk"
                    )
                if payload["component"] != "line" or payload["basis"] != "reconciled":
                    raise RobotConfigError(
                        "BILLING_COST_COVERAGE_INVALID", "Only reconciled line costs can be complete"
                    )
                tenant = self.uow.billing.tenant(scope.tenant_id, scope.organization_id)
                if tenant is None:
                    raise RobotConfigError("TENANT_NOT_FOUND", "Tenant not found")
                expected_start, expected_end = _period_bounds(period, tenant.billing_timezone)
                start = payload.get("coverage_start_at")
                end = payload.get("coverage_end_at")
                if start != expected_start or end != expected_end:
                    raise RobotConfigError(
                        "BILLING_COST_COVERAGE_INVALID", "Complete coverage must match the billing month"
                    )
                actual = self.uow.billing_costs.count_trunk_calls(
                    payload["trunk_id"], scope.organization_id, scope.tenant_id, start, end
                )
                if actual != payload.get("source_call_count"):
                    raise RobotConfigError(
                        "BILLING_COST_COVERAGE_INVALID", "Coverage Call count does not match"
                    )
        existing = self.uow.billing_costs.entry_by_source(
            scope.organization_id, payload["source"], payload["source_ref"]
        )
        if existing and existing.source_hash != source_hash and payload["source"] != "agent_report":
            raise RobotConfigError(
                "BILLING_COST_SOURCE_CONFLICT", "The same cost source has a different amount"
            )
        entry = self.uow.billing_costs.entry_for_update(key)
        if payload.get("is_complete") and self.uow.billing_costs.list_complete_trunk_overlaps(
            payload["trunk_id"], payload["coverage_start_at"], payload["coverage_end_at"],
            exclude_id=entry.id if entry else None,
        ):
            raise RobotConfigError(
                "BILLING_COST_COVERAGE_INVALID", "Complete coverage intervals overlap"
            )
        values = dict(
            organization_id=scope.organization_id, tenant_id=tenant_id,
            scope_type=payload["scope_type"], call_id=payload.get("call_id"),
            trunk_id=payload.get("trunk_id"), billing_period=period,
            component=payload["component"], basis=payload["basis"], amount=payload["amount"],
            currency=payload["currency"], source=payload["source"],
            source_ref=payload["source_ref"], source_hash=source_hash,
            coverage_start_at=payload.get("coverage_start_at"),
            coverage_end_at=payload.get("coverage_end_at"),
            is_complete=payload.get("is_complete"),
            source_call_count=payload.get("source_call_count"),
            coverage_hash=payload.get("coverage_hash"), recorded_by=actor,
        )
        if entry is None:
            entry = self.uow.billing_costs.create_entry(
                id=new_id("cost"), entry_key=key, revision=1,
                recorded_at=self.clock(), **values,
            )
        else:
            entry.reporting_amount = None
            entry.reporting_currency = None
            entry.fx_rate_id = None
            for key_name, value in values.items():
                setattr(entry, key_name, value)
            entry.revision += 1
            entry.recorded_at = self.clock()
        if commit:
            self.uow.commit()
        return cost_view(entry)

    @_rollback_async_on_error
    async def sync_ai(self, scope, start_at, end_at):
        if self.agent_client is None:
            raise RobotConfigError("AGENT_REPORT_UNAVAILABLE", "Agent report client is unavailable")
        if (end_at - start_at).total_seconds() > 92 * 86400:
            raise RobotConfigError("BILLING_TIME_RANGE_INVALID", "AI sync window cannot exceed 92 days")
        charges = self.uow.billing_costs.list_charges_for_sync(
            scope.organization_id, scope.tenant_id, start_at, end_at
        )
        charge_map = {charge.call_id: charge for charge in charges}
        records = {}
        incomplete = set()
        cursor = None
        fetched = 0
        while True:
            result = await self.agent_client.list_records({
                "start_at": start_at.isoformat() + "Z", "end_at": end_at.isoformat() + "Z",
                "source": "fastcall_outbound", "cursor": cursor, "limit": 200,
            }, scope)
            items = result["items"]
            fetched += len(items)
            for record in items:
                call_id = record.get("call_uuid")
                if call_id not in charge_map:
                    continue
                if record.get("total_cost") is None:
                    incomplete.add(call_id)
                    continue
                item = records.setdefault(call_id, {"amount": Decimal(0), "ids": []})
                record_id = str(record.get("record_id") or record["id"])
                if record_id in item["ids"]:
                    continue
                item["amount"] += Decimal(str(record["total_cost"]))
                item["ids"].append(record_id)
            cursor = result.get("next_cursor")
            if not cursor:
                break
        expected = (result.get("summary") or {}).get("total_records")
        if expected is not None and fetched != expected:
            raise RobotConfigError(
                "AGENT_REPORT_UNAVAILABLE", "Agent record pages are incomplete; retry synchronization"
            )
        for call_id, item in records.items():
            if call_id in incomplete:
                continue
            self.upsert_cost(scope, {
                "scope_type": "call", "call_id": call_id, "component": "ai",
                "basis": "estimated", "amount": item["amount"], "currency": "USD",
                "source": "agent_report", "source_ref": ",".join(sorted(item["ids"])),
            }, "system", commit=False)
        self.uow.commit()
        return {
            "synced_call_count": len(set(records) - incomplete),
            "incomplete_call_ids": sorted(set(charge_map) - set(records) | incomplete),
        }

    @_rollback_on_error
    def margin(self, scope, period, reporting_currency="CNY", recalculate=False):
        charges = self.uow.billing_costs.list_period_charges(
            scope.organization_id, scope.tenant_id, period
        )
        entries = self.uow.billing_costs.list_period_entries(
            scope.organization_id, scope.tenant_id, period
        )
        line_estimates = {
            estimate.call_id: estimate
            for estimate in self.uow.line_costs.list_estimates_for_calls(
                scope.organization_id, scope.tenant_id, [charge.call_id for charge in charges]
            )
        }
        if recalculate:
            for item in [*charges, *entries, *line_estimates.values()]:
                item.reporting_amount = None
                item.reporting_currency = None
                item.fx_rate_id = None
        revenue = Decimal(0)
        line_cost = Decimal(0)
        ai_cost = Decimal(0)
        missing = []
        estimated = False
        call_map = {charge.call_id: self.uow.calls.get(charge.call_id) for charge in charges}
        entries_by_call = {}
        period_entries = []
        for entry in entries:
            if entry.scope_type == "call":
                entries_by_call.setdefault(entry.call_id, []).append(entry)
            else:
                period_entries.append(entry)
        for charge in charges:
            if (
                charge.status != "priced"
                or charge.amount_minor is None
                or (charge.amount_minor != 0 and not charge.currency)
            ):
                missing.append(f"charge:{charge.call_id}")
                continue
            revenue += self._convert_or_missing(
                scope, period, Decimal(charge.amount_minor or 0) / 100,
                charge.currency, reporting_currency, charge,
                missing, f"fx_revenue:{charge.call_id}",
            )
            call = call_map[charge.call_id]
            call_entries = entries_by_call.get(charge.call_id, [])
            if call and any((
                call.dial_requested_at, getattr(call, "line_attempt_at", None), call.ringing_at,
                call.communication_started_at, call.communication_channel_uuid,
            )):
                reconciled = [
                    entry for entry in call_entries
                    if entry.component == "line" and entry.basis == "reconciled"
                ]
                current_estimate = line_estimates.get(charge.call_id)
                line_not_applicable = (
                    not reconciled and current_estimate is not None
                    and current_estimate.status == "not_applicable"
                )
                if len(reconciled) > 1:
                    selected = None
                    missing.append(f"line_conflict:{charge.call_id}")
                elif reconciled:
                    selected = reconciled[0]
                elif current_estimate is not None:
                    selected = current_estimate if current_estimate.status == "estimated" else None
                else:
                    selected = self._select(call_entries, "line")
                if line_not_applicable:
                    pass
                elif selected is None:
                    missing.append(f"line:{charge.call_id}")
                else:
                    line_cost += self._convert_or_missing(
                        scope, period, selected.amount, selected.currency,
                        reporting_currency, selected,
                        missing, f"fx_line:{charge.call_id}",
                    )
                    estimated = estimated or getattr(selected, "basis", "estimated") == "estimated"
            if charge.communication_started_at is not None:
                selected = self._select(call_entries, "ai")
                if selected is None:
                    missing.append(f"ai:{charge.call_id}")
                else:
                    ai_cost += self._convert_or_missing(
                        scope, period, selected.amount, selected.currency,
                        reporting_currency, selected,
                        missing, f"fx_ai:{charge.call_id}",
                    )
                    estimated = True
        dedicated = [entry for entry in period_entries if entry.tenant_id == scope.tenant_id and entry.is_complete]
        if dedicated:
            trunk_ids = {call.trunk_id for call in call_map.values() if call is not None}
            valid = (
                len(dedicated) == 1
                and all(
                    charge.status == "priced"
                    and charge.amount_minor is not None
                    and (charge.amount_minor == 0 or bool(charge.currency))
                    for charge in charges
                )
                and len(trunk_ids) == 1
                and trunk_ids == {dedicated[0].trunk_id}
                and self.uow.billing_costs.trunk_tenant_ids(
                    dedicated[0].trunk_id, scope.organization_id
                ) == {scope.tenant_id}
                and self.uow.billing_costs.count_trunk_calls(
                    dedicated[0].trunk_id, scope.organization_id, scope.tenant_id,
                    dedicated[0].coverage_start_at, dedicated[0].coverage_end_at,
                ) == dedicated[0].source_call_count
            )
            if valid:
                missing = [
                    item for item in missing
                    if not item.startswith(("line:", "fx_line:", "line_conflict:"))
                ]
                line_cost = self._convert_or_missing(
                    scope, period, dedicated[0].amount, dedicated[0].currency,
                    reporting_currency, dedicated[0], missing, "fx_line_period",
                )
            else:
                missing.append("line_period_coverage")
        shared = [entry for entry in period_entries if entry.tenant_id is None]
        if shared:
            missing.append("shared_line_allocation")
        self.uow.commit()
        margin = (
            revenue - line_cost - ai_cost
            if any(
                charge.status == "priced"
                and charge.amount_minor is not None
                and (charge.amount_minor == 0 or bool(charge.currency))
                for charge in charges
            ) else None
        )
        return {
            "period": period, "reporting_currency": reporting_currency,
            "customer_amount": str(revenue), "line_cost": str(line_cost),
            "ai_cost": str(ai_cost), "margin": str(margin) if margin is not None else None,
            "estimated": estimated, "missing_components": sorted(set(missing)),
            "cost_status": "incomplete" if missing else ("estimated" if estimated else "reconciled"),
        }

    def _convert_or_missing(self, scope, period, amount, currency, reporting_currency, item, missing, key):
        try:
            return self._convert(scope, period, amount, currency, reporting_currency, item)
        except RobotConfigError as error:
            if error.code != "BILLING_FX_REQUIRED":
                raise
            missing.append(key)
            return Decimal(0)

    def _convert(self, scope, period, amount, currency, reporting_currency, item):
        if amount == 0 and currency is None:
            item.reporting_amount = amount
            item.reporting_currency = reporting_currency
            item.fx_rate_id = None
            return amount
        if currency == reporting_currency:
            item.reporting_amount = amount
            item.reporting_currency = reporting_currency
            item.fx_rate_id = None
            return amount
        if item.reporting_amount is not None:
            if item.reporting_currency != reporting_currency:
                raise RobotConfigError(
                    "BILLING_FX_REQUIRED", "A new reporting currency requires explicit recalculation"
                )
            return item.reporting_amount
        rate = self.uow.billing_costs.latest_fx(
            scope.organization_id, period, currency, reporting_currency
        )
        if rate is None:
            raise RobotConfigError(
                "BILLING_FX_REQUIRED", "A billing-period FX rate is required"
            )
        item.reporting_amount = amount * rate.rate
        item.reporting_currency = reporting_currency
        item.fx_rate_id = rate.id
        return item.reporting_amount

    @staticmethod
    def _select(entries, component):
        candidates = [entry for entry in entries if entry.component == component]
        reconciled = [entry for entry in candidates if entry.basis == "reconciled"]
        return reconciled[0] if reconciled else (candidates[0] if candidates else None)
