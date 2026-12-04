import base64
import hashlib
import hmac
import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from fastcall_core.domain.errors import RobotConfigError


def decode_keys(value, name):
    try:
        raw = json.loads(value or "{}")
        keys = {
            version: base64.b64decode(encoded, validate=True)
            for version, encoded in raw.items()
        }
    except (ValueError, TypeError, AttributeError) as error:
        raise RuntimeError(f"{name} must be a JSON object of base64 keys") from error
    if not keys or any(len(key) != 32 for key in keys.values()):
        raise RuntimeError(f"{name} must contain at least one 32-byte key")
    return keys


class SecretCodec:
    def __init__(self, keys, active_version):
        self.keys = dict(keys)
        self.active_version = active_version
        if active_version not in self.keys:
            raise RuntimeError("Active encryption key version is not configured")

    def encrypt(self, value, aad=None):
        if isinstance(value, str):
            value = value.encode("utf-8")
        if isinstance(aad, str):
            aad = aad.encode("utf-8")
        nonce = os.urandom(12)
        return nonce + AESGCM(self.keys[self.active_version]).encrypt(nonce, value, aad)

    def encrypt_json(self, value):
        return self.encrypt(json.dumps(value, separators=(",", ":")))

    def decrypt(self, value, key_version, aad=None):
        if key_version not in self.keys:
            raise RobotConfigError("ENCRYPTION_KEY_UNAVAILABLE", "Encryption key version is unavailable")
        if not isinstance(value, bytes) or len(value) < 29:
            raise RobotConfigError("DECRYPTION_FAILED", "Encrypted value is invalid")
        if isinstance(aad, str):
            aad = aad.encode("utf-8")
        try:
            plaintext = AESGCM(self.keys[key_version]).decrypt(value[:12], value[12:], aad)
            return plaintext.decode("utf-8")
        except (ValueError, UnicodeDecodeError, InvalidTag) as error:
            raise RobotConfigError("DECRYPTION_FAILED", "Unable to decrypt value") from error

    def decrypt_json(self, value, key_version):
        try:
            result = json.loads(self.decrypt(value, key_version))
        except json.JSONDecodeError as error:
            raise RobotConfigError("DECRYPTION_FAILED", "Encrypted JSON value is invalid") from error
        if not isinstance(result, dict):
            raise RobotConfigError("DECRYPTION_FAILED", "Encrypted variables must be an object")
        return result


class PhoneHmac:
    def __init__(self, keys, active_version):
        self.keys = dict(keys)
        self.active_version = active_version
        if active_version not in self.keys:
            raise RuntimeError("Active HMAC key version is not configured")

    def sign(self, phone, version=None):
        version = version or self.active_version
        if version not in self.keys:
            raise RobotConfigError("HMAC_KEYS_UNAVAILABLE", "HMAC key version is unavailable")
        return hmac.new(self.keys[version], phone.encode("ascii"), hashlib.sha256).hexdigest()

    def all_versions(self, phone):
        return [(self.sign(phone, version), version) for version in sorted(self.keys)]
