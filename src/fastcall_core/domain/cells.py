import ipaddress
import re
from urllib.parse import urlsplit


DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


def is_valid_cell_dispatch_url(value):
    if (
        not value
        or any(not char.isprintable() or char.isspace() for char in value)
        or "?" in value
        or "#" in value
    ):
        return False
    try:
        parsed = urlsplit(value)
        parsed.port
        hostname = parsed.hostname
        if (
            parsed.scheme not in {"http", "https"}
            or not hostname
            or parsed.username is not None
        ):
            return False
        if ":" in hostname:
            if not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?", parsed.netloc):
                return False
            ipaddress.IPv6Address(hostname)
        else:
            if "[" in parsed.netloc or "]" in parsed.netloc:
                return False
            if re.fullmatch(r"[0-9.]+", hostname):
                ipaddress.IPv4Address(hostname)
                return True
            hostname = hostname.encode("idna").decode("ascii").rstrip(".")
            if len(hostname) > 253 or any(
                not re.fullmatch(DNS_LABEL, label) for label in hostname.split(".")
            ):
                return False
    except (ValueError, UnicodeError):
        return False
    return True
