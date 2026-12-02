from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from core.database import Base
from modules.llm_gateway.errors import classify_error
from modules.llm_gateway.registry import ModelCaps, ModelRegistryService


async def test_model_registry_gating_and_error_matrix() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with factory() as session:
            svc = ModelRegistryService(session)
            verified = await svc.upsert_model(
                model_id="openai/gpt-4o-mini",
                provider="openrouter",
                caps=ModelCaps(tool_calling=True, structured_output=True, caching=True),
                status="verified",
                eval_score=0.96,
            )
            experimental = await svc.upsert_model(
                model_id="liquid/lfm-3-1.7b:free",
                provider="openrouter",
                caps=ModelCaps(tool_calling=True, structured_output=False, caching=False),
                status="experimental",
            )
            blocked = await svc.upsert_model(
                model_id="legacy/deprecated-model",
                provider="openai",
                status="blocked",
            )

            d_ok = svc.check_capabilities(verified, needs_tools=True, requested_mutating=True)
            assert d_ok.allowed is True
            assert d_ok.allow_mutating_tools is True

            d_exp = svc.check_capabilities(experimental, needs_tools=True, requested_mutating=True)
            assert d_exp.allowed is True
            assert d_exp.allow_mutating_tools is False
            assert d_exp.warning is not None

            d_blk = svc.check_capabilities(blocked)
            assert d_blk.allowed is False

            err_byok = classify_error(401, "Invalid key", key_mode="byok")
            assert err_byok.category == "AUTH"
            assert "rotate" in err_byok.user_action.lower()

            err_managed = classify_error(402, "Quota exceeded", key_mode="managed")
            assert err_managed.category == "QUOTA"
            assert "support" in err_managed.user_action.lower()
    finally:
        await engine.dispose()
