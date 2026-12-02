"""Regression tests for secrets at rest.

Three defects are pinned here. Provider-profile keys were stored with a repeating
SHA-256 keystream (no nonce, no MAC) keyed by the upstream LLM key, falling back to the
literal "vektor-local"; channel credentials were written in plaintext whenever no master
key was set, and anything shorter than eight characters was never encrypted at all; and
the BYOK vault fell back to a literal master key shipped in the source.
"""

import base64
import hashlib
from itertools import cycle

import pytest
from cryptography.exceptions import InvalidTag
from pydantic import SecretStr

from core.config.settings import Settings, deployment_secret
from modules.channels.security import (
    ChannelSecretUnavailableError,
    channel_master_key,
    decrypt_channel_config,
    encrypt_channel_config,
)
from modules.llm_gateway.vault import VALUE_PREFIX, decrypt_value, encrypt_value
from modules.settings.profile_models import ProviderProfile
from modules.settings.profile_repo import ProfileSecretUnavailableError, ProviderProfileRepository


class _Session:
    async def flush(self) -> None:
        return None


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", **overrides)  # type: ignore[call-arg]


def _legacy_seal(raw: str, secret: str) -> str:
    """Reproduce the retired scheme so a legacy row can be exercised."""
    mask = hashlib.sha256(secret.encode("utf-8")).digest()
    xored = bytes(b ^ m for b, m in zip(raw.encode("utf-8"), cycle(mask)))
    return base64.urlsafe_b64encode(xored).decode("ascii")


def _profile(sealed: str) -> ProviderProfile:
    return ProviderProfile(
        id="profile-1",
        tenant_id="acme",
        user_id="alice",
        label="Default",
        provider="openai",
        model="gpt-4o-mini",
        api_key_encrypted=sealed,
        is_default=True,
    )


def test_profile_secret_uses_the_dedicated_key_and_never_the_llm_key() -> None:
    assert deployment_secret(_settings(kms_master_key=SecretStr("kms-key"))) == "kms-key"
    assert deployment_secret(_settings(llm_api_key=SecretStr("sk-upstream"))) == ""
    assert deployment_secret(_settings()) == ""


def test_sealed_value_contains_no_plaintext_and_is_bound_to_its_owner() -> None:
    sealed = encrypt_value(
        "sk-live-abcdef123456", master_key="kms-key", tenant_id="acme", key_id="profile:p1"
    )
    assert sealed.startswith(VALUE_PREFIX)
    assert "abcdef123456" not in sealed
    assert (
        decrypt_value(sealed, master_key="kms-key", tenant_id="acme", key_id="profile:p1")
        == "sk-live-abcdef123456"
    )
    with pytest.raises(InvalidTag):
        decrypt_value(sealed, master_key="kms-key", tenant_id="acme", key_id="profile:p2")
    with pytest.raises(InvalidTag):
        decrypt_value(sealed, master_key="other-key", tenant_id="acme", key_id="profile:p1")


def test_saving_a_profile_key_without_a_deployment_key_fails_closed() -> None:
    repo = ProviderProfileRepository(_Session(), app_secret="")  # type: ignore[arg-type]
    record = _profile("")
    with pytest.raises(ProfileSecretUnavailableError):
        repo._seal("sk-live-abcdef123456", record)


def test_a_legacy_profile_key_is_re_sealed_on_first_read() -> None:
    secret = "sk-upstream"
    legacy = _legacy_seal("sk-legacy-key-value", secret)
    repo = ProviderProfileRepository(
        _Session(),  # type: ignore[arg-type]
        app_secret="kms-key",
        legacy_secret=secret,
    )
    record = _profile(legacy)
    assert repo.decrypt_key(record) == "sk-legacy-key-value"

    import asyncio

    asyncio.run(repo.upgrade_legacy_secret(record))
    assert record.api_key_encrypted is not None
    assert record.api_key_encrypted.startswith(VALUE_PREFIX)
    assert repo.decrypt_key(record) == "sk-legacy-key-value"


def test_channel_credentials_cannot_be_stored_in_the_clear() -> None:
    config = {"bot_token": "123456:AAH-short", "verify_token": "plain"}
    with pytest.raises(ChannelSecretUnavailableError):
        encrypt_channel_config(
            config, master_key="", tenant_id="acme", connector_id="c1"
        )


def test_shipped_short_channel_secrets_are_encrypted_too() -> None:
    """The retired code skipped anything under eight characters."""
    config = {"app_secret": "abc", "verify_token": "plain"}
    sealed = encrypt_channel_config(
        config, master_key="deployment-key", tenant_id="acme", connector_id="c1"
    )
    assert sealed["app_secret"].startswith(VALUE_PREFIX)
    assert sealed["verify_token"] == "plain"
    opened = decrypt_channel_config(
        sealed, master_key="deployment-key", tenant_id="acme", connector_id="c1"
    )
    assert opened == config


def test_channel_config_without_master_key_cannot_be_opened() -> None:
    sealed = encrypt_channel_config(
        {"bot_token": "123456:AAH-token-value"},
        master_key="deployment-key",
        tenant_id="acme",
        connector_id="c1",
    )
    with pytest.raises(ChannelSecretUnavailableError):
        decrypt_channel_config(sealed, master_key="", tenant_id="acme", connector_id="c1")


def test_channel_master_key_follows_the_deployment_key_policy() -> None:
    assert channel_master_key(_settings(kms_master_key=SecretStr("kms-key"))) == "kms-key"
    assert channel_master_key(_settings()) == ""
