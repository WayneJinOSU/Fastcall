import base64
import hashlib
import hmac
import secrets


def hash_password(password: str, salt=None, iterations=310000) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.urlsafe_b64encode(salt).decode()}${base64.urlsafe_b64encode(digest).decode()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt, expected = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hash_password(password, base64.urlsafe_b64decode(salt), int(iterations))
        return hmac.compare_digest(actual, encoded)
    except (ValueError, TypeError):
        return False


def generate_password(length=20) -> str:
    alphabet = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789!@#$%&*"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def normalize_email(value: str) -> str:
    return (value or "").strip().casefold()


def validate_password_strength(password: str, email: str, display_name: str) -> None:
    from fastcall_core.domain.errors import RobotConfigError

    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        raise RobotConfigError("INVALID_PASSWORD", "密码长度需为 12–128 个字符")
    if password.strip() != password:
        raise RobotConfigError("INVALID_PASSWORD", "密码不能包含首尾空格")
    lowered = password.casefold()
    for forbidden in (email, display_name):
        if forbidden and lowered == forbidden.casefold():
            raise RobotConfigError("INVALID_PASSWORD", "密码不能与账号或显示名相同")
