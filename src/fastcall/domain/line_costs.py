from decimal import Decimal, ROUND_HALF_UP

import phonenumbers

from fastcall.domain.billing import _number_type
from fastcall_core.domain.errors import RobotConfigError


FORMULA_VERSION = "grid_minimum_v1"
MATCHER_VERSION = "type_then_longest_prefix_v1"
AMOUNT_QUANTUM = Decimal("0.000001")


def validate_cost_rule(minimum_seconds, increment_seconds, unit_cost=0, connection_fee=0):
    if unit_cost < 0 or connection_fee < 0:
        raise RobotConfigError("SUPPLIER_COST_RULE_INVALID", "Supplier costs must not be negative")
    if increment_seconds <= 0:
        raise RobotConfigError("SUPPLIER_COST_RULE_INVALID", "Billing increment must be positive")
    if minimum_seconds < 0 or minimum_seconds % increment_seconds:
        raise RobotConfigError(
            "SUPPLIER_COST_RULE_INVALID", "Minimum seconds must be a multiple of the billing increment"
        )


def select_supplier_cost_rate(rates, destination, started_at):
    candidates = [
        rate for rate in rates
        if destination.startswith(rate.destination_prefix)
        and rate.effective_from <= started_at
        and (rate.effective_to is None or rate.effective_to > started_at)
    ]
    if not candidates:
        raise RobotConfigError("SUPPLIER_COST_RATE_REQUIRED", "No supplier cost rate matches")
    try:
        inferred_type = _number_type(destination)
        expected_country = phonenumbers.region_code_for_number(phonenumbers.parse(destination, None))
    except phonenumbers.NumberParseException as error:
        raise RobotConfigError("SUPPLIER_COST_RATE_REQUIRED", "Destination is invalid") from error
    if inferred_type is not None:
        exact = [rate for rate in candidates if rate.number_type == inferred_type]
        candidates = exact or [rate for rate in candidates if rate.number_type == "any"]
    if not candidates:
        raise RobotConfigError("SUPPLIER_COST_RATE_REQUIRED", "No supplier cost rate matches")
    longest = max(len(rate.destination_prefix) for rate in candidates)
    candidates = [rate for rate in candidates if len(rate.destination_prefix) == longest]
    if not candidates:
        raise RobotConfigError("SUPPLIER_COST_RATE_REQUIRED", "No supplier cost rate matches")
    if len({rate.number_type for rate in candidates}) != 1:
        raise RobotConfigError("SUPPLIER_COST_RATE_AMBIGUOUS", "Number-type cost rates are ambiguous")
    if len({rate.country_code for rate in candidates}) != 1:
        raise RobotConfigError("SUPPLIER_COST_RATE_AMBIGUOUS", "Country cost rates are ambiguous")
    selected = max(candidates, key=lambda rate: rate.effective_from)
    if expected_country and selected.country_code != expected_country:
        raise RobotConfigError(
            "SUPPLIER_COST_RATE_AMBIGUOUS", "Supplier cost rate country does not match the destination"
        )
    return selected


def calculate_line_cost(rate, duration_microseconds):
    if duration_microseconds < 0:
        raise RobotConfigError("LINE_COST_FACT_INVALID", "Communication end must not precede start")
    validate_cost_rule(
        rate.minimum_billable_seconds, rate.billing_increment_seconds,
        rate.unit_cost_per_minute, rate.connection_fee,
    )
    actual_seconds = (duration_microseconds + 999_999) // 1_000_000
    increment = rate.billing_increment_seconds
    rounded_seconds = ((actual_seconds + increment - 1) // increment) * increment
    charged_seconds = max(rate.minimum_billable_seconds, rounded_seconds)
    unrounded = (
        Decimal(rate.unit_cost_per_minute) * charged_seconds / Decimal(60)
        + Decimal(rate.connection_fee)
    )
    return {
        "actual_seconds": actual_seconds,
        "charged_seconds": charged_seconds,
        "unrounded_amount": unrounded,
        "amount": unrounded.quantize(AMOUNT_QUANTUM, rounding=ROUND_HALF_UP),
    }
