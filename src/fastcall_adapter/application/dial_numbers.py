import re

from fastcall_core.domain.errors import RobotConfigError


E164 = re.compile(r"^\+[1-9][0-9]{1,14}$")


def validate_callee(callee):
    if not E164.fullmatch(callee or ""):
        raise RobotConfigError("INVALID_CALLEE", "Callee must be an E.164 phone number")
    return callee


def dial_callee(callee, plus_replacement=""):
    validate_callee(callee)
    if plus_replacement:
        return plus_replacement + callee[1:]
    return callee
