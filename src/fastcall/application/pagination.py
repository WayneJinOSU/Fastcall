import base64
import json

from fastcall_core.domain.errors import RobotConfigError


def encode_cursor(filters, after):
    raw = json.dumps({"filters": filters, "after": after}, sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def read_cursor(cursor):
    if not cursor:
        return None
    try:
        raw = base64.b64decode(
            cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
        )
        value = json.loads(raw)
        if not isinstance(value, dict) or not isinstance(value.get("filters"), dict):
            raise ValueError("Cursor must contain filters")
        return value
    except (ValueError, UnicodeError) as error:
        raise RobotConfigError("INVALID_CURSOR", "Cursor is invalid") from error


def decode_cursor(cursor, filters):
    value = read_cursor(cursor)
    if value is None:
        return None
    if value.get("filters") != filters:
        raise RobotConfigError("INVALID_CURSOR", "Cursor filters do not match the request")
    after = value.get("after")
    if not isinstance(after, list) or not after:
        raise RobotConfigError("INVALID_CURSOR", "Cursor position is missing or invalid")
    return after
