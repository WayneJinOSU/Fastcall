import json
import os
import re


def load_inventory():
    raw = os.getenv("FASTCALL_SIP_INVENTORY_JSON", "").strip()
    if raw:
        values = json.loads(raw)
        if not isinstance(values, list) or not values:
            raise RuntimeError("FASTCALL_SIP_INVENTORY_JSON must be a non-empty list")
        result = {}
        for value in values:
            if not isinstance(value, dict):
                raise RuntimeError("SIP inventory entries must be objects")
            code = value.get("code", "")
            if not re.fullmatch(r"[A-Za-z0-9_-]+", code) or code in result:
                raise RuntimeError("SIP inventory codes must be valid and unique")
            if not re.fullmatch(r"[A-Za-z0-9.-]+", value.get("host", "")):
                raise RuntimeError("SIP inventory host is invalid")
            result[code] = {
                **value,
                "code": code,
                "register": bool(value.get("register", True)),
                "port": int(value.get("port", 5060)),
                "transport": value.get("transport", "udp"),
            }
        return result
    code = os.getenv("FREESWITCH_SIP_GATEWAY", "").strip()
    if not code:
        return {}
    return {
        code: {
            "code": code,
            "host": os.getenv("FREESWITCH_SIP_HOST", "").strip(),
            "register": os.getenv("FREESWITCH_SIP_REGISTER", "true").strip().lower()
            in {"1", "true", "yes", "on"},
        }
    }
