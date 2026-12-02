import base64
import hashlib
from itertools import cycle

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config.settings import Settings, deployment_secret
from core.models import new_uuid
from modules.llm_gateway.vault import VALUE_PREFIX, decrypt_value, encrypt_value
from modules.settings.profile_models import ProviderProfile


class ProfileSecretUnavailableError(Exception):
    """Raised when a saved key exists but the deployment has no key to seal or open it."""


def profile_secret(settings: Settings) -> str:
    """Deployment key that seals saved provider profiles; empty when none is configured."""
    return deployment_secret(settings)


def legacy_profile_secret(settings: Settings) -> str:
    """Secret the retired XOR scheme used. Only read so old rows can be re-sealed."""
    if settings.llm_api_key is not None and settings.llm_api_key.get_secret_value().strip():
        return settings.llm_api_key.get_secret_value().strip()
    return "vektor-local"


def _is_valid_header_key(value: str) -> bool:
    """HTTP header credentials must be printable ASCII without control characters."""
    return bool(value) and all(32 <= ord(ch) <= 126 for ch in value)


def _legacy_reveal(protected: str, *, app_secret: str) -> str | None:
    """Open a value written by the retired repeating-keystream scheme."""
    if not app_secret:
        return None
    mask = hashlib.sha256(app_secret.encode("utf-8")).digest()
    try:
        raw = base64.urlsafe_b64decode(protected.encode("ascii"))
        plain = bytes(b ^ m for b, m in zip(raw, cycle(mask))).decode("ascii")
    except (ValueError, UnicodeDecodeError):
        return None
    return plain if _is_valid_header_key(plain) else None


class ProviderProfileIn(BaseModel):
    label: str = Field(..., min_length=1, max_length=80)
    provider: str = Field(..., min_length=1, max_length=32)
    model: str = Field(..., min_length=1, max_length=128)
    base_url: str | None = Field(default=None, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    is_default: bool = False


class ProviderProfileOut(BaseModel):
    id: str
    label: str
    provider: str
    model: str
    base_url: str | None = None
    api_key_configured: bool
    is_default: bool


class ProviderProfileRepository:
    """Tenant- and user-scoped CRUD for multiple saved AI provider APIs."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        app_secret: str = "",
        legacy_secret: str = "",
    ) -> None:
        self._session = session
        self._secret = app_secret.strip()
        self._legacy_secret = legacy_secret

    async def list_profiles(self, *, tenant_id: str, user_id: str) -> list[ProviderProfileOut]:
        stmt = (
            select(ProviderProfile)
            .where(
                ProviderProfile.tenant_id == tenant_id,
                ProviderProfile.user_id == user_id,
            )
            .order_by(ProviderProfile.is_default.desc(), ProviderProfile.created_at.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        for row in rows:
            await self.upgrade_legacy_secret(row)
        return [self._to_out(r) for r in rows]

    async def get_profile(
        self,
        *,
        profile_id: str,
        tenant_id: str,
        user_id: str,
    ) -> ProviderProfile | None:
        stmt = select(ProviderProfile).where(
            ProviderProfile.id == profile_id,
            ProviderProfile.tenant_id == tenant_id,
            ProviderProfile.user_id == user_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_profile(
        self,
        *,
        tenant_id: str,
        user_id: str,
        payload: ProviderProfileIn,
    ) -> ProviderProfileOut:
        if payload.is_default:
            await self._clear_defaults(tenant_id=tenant_id, user_id=user_id)
        record = ProviderProfile(
            id=new_uuid(),
            tenant_id=tenant_id,
            user_id=user_id,
            label=payload.label.strip(),
            provider=payload.provider.strip(),
            model=payload.model.strip(),
            base_url=payload.base_url.strip() if payload.base_url else None,
            is_default=payload.is_default,
        )
        if payload.api_key and payload.api_key.strip():
            record.api_key_encrypted = self._seal(payload.api_key.strip(), record)
        self._session.add(record)
        await self._session.flush()
        return self._to_out(record)

    async def delete_profile(self, *, profile_id: str, tenant_id: str, user_id: str) -> bool:
        record = await self.get_profile(
            profile_id=profile_id,
            tenant_id=tenant_id,
            user_id=user_id,
        )
        if record is None:
            return False
        await self._session.delete(record)
        await self._session.flush()
        return True

    def decrypt_key(self, record: ProviderProfile) -> str | None:
        """Return the profile's API key, or None when the profile stores no key."""
        sealed = record.api_key_encrypted
        if not sealed:
            return None
        if sealed.startswith(VALUE_PREFIX):
            if not self._secret:
                raise ProfileSecretUnavailableError(
                    "No deployment key is configured to open saved provider keys."
                )
            try:
                plain = decrypt_value(
                    sealed,
                    master_key=self._secret,
                    tenant_id=record.tenant_id,
                    key_id=f"profile:{record.id}",
                )
            except Exception as exc:
                raise ProfileSecretUnavailableError(
                    "Saved provider API key cannot be decrypted; re-save it in Settings."
                ) from exc
            if not _is_valid_header_key(plain):
                raise ProfileSecretUnavailableError(
                    "Saved provider API key is corrupted; re-save it in Settings."
                )
            return plain
        return _legacy_reveal(sealed, app_secret=self._legacy_secret)

    async def upgrade_legacy_secret(self, record: ProviderProfile) -> None:
        """Re-seal a key written by the retired scheme. No-op for current rows."""
        sealed = record.api_key_encrypted
        if not sealed or sealed.startswith(VALUE_PREFIX) or not self._secret:
            return
        plain = _legacy_reveal(sealed, app_secret=self._legacy_secret)
        if not plain:
            return
        record.api_key_encrypted = self._seal(plain, record)
        await self._session.flush()

    def _seal(self, plaintext: str, record: ProviderProfile) -> str:
        if not self._secret:
            raise ProfileSecretUnavailableError(
                "Saving provider API keys requires VEKTOR_KMS_MASTER_KEY "
                "or VEKTOR_AUTH_SESSION_SECRET."
            )
        return encrypt_value(
            plaintext,
            master_key=self._secret,
            tenant_id=record.tenant_id,
            key_id=f"profile:{record.id}",
        )

    async def _clear_defaults(self, *, tenant_id: str, user_id: str) -> None:
        stmt = select(ProviderProfile).where(
            ProviderProfile.tenant_id == tenant_id,
            ProviderProfile.user_id == user_id,
            ProviderProfile.is_default.is_(True),
        )
        for row in (await self._session.execute(stmt)).scalars().all():
            row.is_default = False

    @staticmethod
    def _to_out(record: ProviderProfile) -> ProviderProfileOut:
        return ProviderProfileOut(
            id=record.id,
            label=record.label,
            provider=record.provider,
            model=record.model,
            base_url=record.base_url,
            api_key_configured=bool(record.api_key_encrypted),
            is_default=record.is_default,
        )
