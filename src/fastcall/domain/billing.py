from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from zoneinfo import ZoneInfo

import phonenumbers

from fastcall_core.domain.errors import RobotConfigError


ROUNDING_MODE = "seconds_ceil_half_up_minor"


def _number_type(destination):
    try:
        parsed = phonenumbers.parse(destination, None)
        kind = phonenumbers.number_type(parsed)
    except phonenumbers.NumberParseException:
        return None
    if kind == phonenumbers.PhoneNumberType.MOBILE:
        return "mobile"
    if kind in (phonenumbers.PhoneNumberType.FIXED_LINE, phonenumbers.PhoneNumberType.VOIP):
        return "landline"
    return None


def select_rate(rates, destination, started_at):
    candidates = [
        rate for rate in rates
        if destination.startswith(rate.destination_prefix)
        and rate.effective_from <= started_at
        and (rate.effective_to is None or rate.effective_to > started_at)
    ]
    if not candidates:
        raise RobotConfigError("BILLING_RATE_REQUIRED", "No billing rate matches the destination")
    longest = max(len(rate.destination_prefix) for rate in candidates)
    inferred_type = _number_type(destination)
    if inferred_type is not None:
        exact = [rate for rate in candidates if rate.number_type == inferred_type]
        if exact:
            candidates = exact
        else:
            candidates = [rate for rate in candidates if rate.number_type == "any"]
            if not candidates:
                raise RobotConfigError(
                    "BILLING_RATE_REQUIRED", "Destination number type has no matching rate"
                )
        longest = max(len(rate.destination_prefix) for rate in candidates)
        candidates = [rate for rate in candidates if len(rate.destination_prefix) == longest]
    else:
        candidates = [rate for rate in candidates if len(rate.destination_prefix) == longest]
        number_types = {rate.number_type for rate in candidates}
        if len(number_types) != 1:
            raise RobotConfigError(
                "BILLING_RATE_REQUIRED", "Destination has ambiguous number-type rates"
            )
    number_types = {rate.number_type for rate in candidates}
    if len(candidates) != 1 and len(number_types) != 1:
        raise RobotConfigError(
            "BILLING_RATE_REQUIRED", "Destination has ambiguous number-type rates"
        )
    return max(candidates, key=lambda rate: rate.effective_from)


def amount_minor(unit_price_per_minute, billable_seconds, currency, connection_fee=0):
    digits = {"CNY": 2, "USD": 2, "EUR": 2}.get(currency, 2)
    seconds = Decimal(billable_seconds).to_integral_value(rounding=ROUND_CEILING)
    amount = Decimal(unit_price_per_minute) * seconds / Decimal(60) + Decimal(connection_fee)
    minor = amount * (Decimal(10) ** digits)
    return int(minor.to_integral_value(rounding=ROUND_HALF_UP))


def billing_period(started_at, timezone):
    localized = started_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(timezone))
    return localized.strftime("%Y-%m")
