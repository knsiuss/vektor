import hashlib
import hmac
import time
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from core.config.settings import Settings, deployment_secret
from modules.llm_gateway.vault import (
    VALUE_PREFIX,
    decrypt_api_key,
    decrypt_value,
    encrypt_value,
)

SENSITIVE_CONFIG_KEYS = frozenset({"bot_token", "access_token", "api_key", "app_secret"})
# v1 = the retired per-value envelope; v2 = the shared `enc:v2:` value envelope.
_ENC_PREFIX = "enc:v1:"


def channel_master_key(settings: Settings) -> str:
    """Deployment key for channel credentials; empty when the operator has not set one."""
    return deployment_secret(settings)


class ChannelSecretUnavailableError(Exception):
    """Raised when channel credentials cannot be sealed or opened without a master key."""


def encrypt_channel_config(
    config: dict[str, str],
    *,
    master_key: str,
    tenant_id: str,
    connector_id: str,
) -> dict[str, str]:
    """Envelope-encrypt sensitive channel credentials before DB persistence.

    Fails closed: a credential is never written in the clear, and a deployment with no
    master key cannot store one at all.
    """
    sensitive = [key for key in config if key in SENSITIVE_CONFIG_KEYS and config[key].strip()]
    if sensitive and not master_key.strip():
        raise ChannelSecretUnavailableError(
            "Channel credentials require VEKTOR_KMS_MASTER_KEY to be configured."
        )

    result: dict[str, str] = {}
    for key, value in config.items():
        already_sealed = value.startswith(_ENC_PREFIX) or value.startswith(VALUE_PREFIX)
        should_encrypt = key in SENSITIVE_CONFIG_KEYS and bool(value.strip()) and not already_sealed
        if should_encrypt:
            result[key] = encrypt_value(
                value,
                master_key=master_key,
                tenant_id=tenant_id,
                key_id=f"{connector_id}:{key}",
            )
        else:
            result[key] = value
    return result


def decrypt_channel_config(
    config: dict[str, Any],
    *,
    master_key: str,
    tenant_id: str,
    connector_id: str,
) -> dict[str, str]:
    """Decrypt sensitive channel credentials for outbound API calls."""
    result: dict[str, str] = {}
    for key, raw in config.items():
        value = str(raw)
        if value.startswith(VALUE_PREFIX):
            if not master_key.strip():
                raise ChannelSecretUnavailableError(
                    "Channel credentials cannot be opened: no master key is configured."
                )
            result[key] = decrypt_value(
                value,
                master_key=master_key,
                tenant_id=tenant_id,
                key_id=f"{connector_id}:{key}",
            )
            continue
        if value.startswith(_ENC_PREFIX):
            if not master_key.strip():
                raise ChannelSecretUnavailableError(
                    "Channel credentials cannot be opened: no master key is configured."
                )
            parts = value[len(_ENC_PREFIX) :].split(":", 1)
            if len(parts) == 2:
                wrapped_dek, ciphertext = parts
                result[key] = decrypt_api_key(
                    ciphertext=ciphertext,
                    wrapped_dek=wrapped_dek,
                    master_key=master_key,
                    tenant_id=tenant_id,
                    key_id=f"{connector_id}:{key}",
                )
                continue
            raise ChannelSecretUnavailableError("Channel credential envelope is malformed.")
        result[key] = value
    return result


def verify_meta_signature(raw_body: bytes, signature_header: str | None, app_secret: str) -> bool:
    """Verify Meta WhatsApp X-Hub-Signature-256 HMAC header."""
    if not signature_header or not app_secret:
        return False
    prefix = "sha256="
    if not signature_header.startswith(prefix):
        return False
    expected = hmac.new(app_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature_header[len(prefix) :], expected)


DISCORD_TIMESTAMP_MAX_SKEW_SECONDS = 300


def verify_discord_signature(
    raw_body: bytes,
    signature_hex: str | None,
    timestamp: str | None,
    public_key_hex: str,
    *,
    now: float | None = None,
    max_skew_seconds: int = DISCORD_TIMESTAMP_MAX_SKEW_SECONDS,
) -> bool:
    """Verify Discord Interactions Ed25519 signature and timestamp freshness."""
    if not signature_hex or not timestamp or not public_key_hex:
        return False
    try:
        ts_val = int(timestamp)
        current = time.time() if now is None else now
        if abs(current - ts_val) > max_skew_seconds:
            return False
        pub_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        pub_key.verify(bytes.fromhex(signature_hex), timestamp.encode("utf-8") + raw_body)
        return True
    except (ValueError, InvalidSignature):
        return False
