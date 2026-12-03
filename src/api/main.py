import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import StreamingResponse

from api.auth import resolve_principal
from api.middleware import request_context_middleware
from api.routers import (
    admin,
    approvals,
    artifacts,
    channel_webhooks,
    channels,
    chat,
    conversations,
    evals,
    inbox,
    keys,
    knowledge,
    mcp,
    mcp_servers,
    memory,
    orgs,
    prompts,
    providers,
    public_chat,
    usage,
    widgets,
    workflows,
)
from api.routers import (
    auth as auth_router,
)
from api.security import (
    build_rate_limited_response,
    build_unauthorized_response,
    extract_presented_api_key,
)
from api.security_headers import security_headers_middleware
from core.config.settings import Settings, get_settings
from core.database import create_engine, create_session_factory, init_db
from core.redis_store import build_rate_limiter, build_ttl_store
from modules.approvals import models as _approvals_models  # noqa: F401
from modules.billing import models as _billing_models  # noqa: F401
from modules.channels import models as _channels_models  # noqa: F401
from modules.channels.dedup import WebhookDeduplicator
from modules.conversations import models as _conversation_models  # noqa: F401
from modules.evals import models as _evals_models  # noqa: F401
from modules.identity import models as _identity_models  # noqa: F401
from modules.identity import org_models as _org_models  # noqa: F401
from modules.knowledge import models as _knowledge_models  # noqa: F401
from modules.llm_gateway import models as _gateway_models  # noqa: F401
from modules.mcp_client import models as _mcp_client_models  # noqa: F401
from modules.settings import models as _settings_models  # noqa: F401
from modules.settings import profile_models as _profile_models  # noqa: F401
from modules.usage import models as _usage_models  # noqa: F401
from modules.usage.recorder import UsageRecorder
from modules.widgets import models as _widgets_models  # noqa: F401
from modules.workflows import models as _workflow_models  # noqa: F401


async def _flush_usage(request: Request, response: Response) -> None:
    """Persist buffered usage events once the response is done.

    Streaming responses record their usage while the body is consumed, so the flush has
    to wait for the end of the stream instead of running when the headers return.
    """
    recorder = getattr(request.state, "usage_recorder", None)
    if not isinstance(recorder, UsageRecorder):
        return

    if isinstance(response, StreamingResponse):
        original = response.body_iterator

        async def _drain() -> AsyncIterator[str | bytes | memoryview]:
            try:
                async for chunk in original:
                    yield chunk
            finally:
                await recorder.flush()

        response.body_iterator = _drain()
        return

    await recorder.flush()


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Manage shared HTTP client and database engine across startup and shutdown."""
    settings: Settings = application.state.settings
    engine = create_engine(settings.database_url)
    application.state.db_engine = engine
    application.state.session_factory = create_session_factory(engine)
    if settings.db_auto_create:
        await init_db(engine)

    try:
        async with httpx.AsyncClient() as http_client:
            application.state.http_client = http_client
            yield
    finally:
        await engine.dispose()


READINESS_TIMEOUT_SECONDS = 2.0


def _client_ip(request: Request) -> str:
    """Identify the caller for rate limiting without trusting a spoofable header."""
    return request.client.host if request.client else "unknown"


def _public_widget_key(path: str) -> str | None:
    """Return the widget public key from /api/v1/public/widgets/{key}/..., if present."""
    prefix = "/api/v1/public/widgets/"
    if not path.startswith(prefix):
        return None
    remainder = path[len(prefix) :]
    key = remainder.split("/", 1)[0]
    return key or None


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the Vektor FastAPI application instance."""
    resolved_settings = settings or get_settings()
    valid_api_keys = resolved_settings.parsed_api_keys()
    # Unauthenticated access is only ever permitted in local development, and never when
    # Supabase auth or OAuth providers are configured.
    auth_configured = bool(
        resolved_settings.supabase_url
        or resolved_settings.supabase_jwt_secret
        or resolved_settings.oauth_google_client_id
        or resolved_settings.oauth_github_client_id
    )
    allow_open_access = resolved_settings.app_env == "development" and (
        resolved_settings.dev_bypass_auth or not auth_configured
    )
    dev_bypass = resolved_settings.app_env == "development" and resolved_settings.dev_bypass_auth
    limiter = build_rate_limiter(
        resolved_settings,
        max_requests=(
            resolved_settings.dev_rate_limit_per_minute if dev_bypass else None
        ),
    )

    application = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        description=resolved_settings.app_description,
        debug=resolved_settings.debug,
        docs_url="/docs" if resolved_settings.docs_enabled else None,
        redoc_url="/redoc" if resolved_settings.docs_enabled else None,
        openapi_url="/openapi.json" if resolved_settings.docs_enabled else None,
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.webhook_dedup = WebhookDeduplicator(store=build_ttl_store(resolved_settings))

    @application.middleware("http")
    async def security_and_rate_limit_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        # Health probes are unauthenticated by definition; both liveness and readiness
        # stay outside the limiter so a platform check is never throttled.
        if request.url.path.startswith("/health"):
            return await call_next(request)

        # Public login endpoints run before a session exists; /auth/me and /auth/logout
        # still resolve normally so development open access keeps working.
        path = request.url.path
        if path == "/api/v1/auth/providers" or (
            path.startswith("/api/v1/auth/")
            and (path.endswith("/start") or path.endswith("/callback"))
        ):
            # Anonymous by design, but still cheap to flood: the per-IP bucket keeps an
            # unauthenticated caller on the same footing as everyone else.
            decision = limiter.check(f"auth:{_client_ip(request)}")
            if not decision.allowed:
                return build_rate_limited_response(decision)
            return await call_next(request)

        if path.startswith("/api/v1/public/"):
            origin = request.headers.get("origin")
            cors_headers = {
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type",
                "Vary": "Origin",
            }
            if origin:
                cors_headers["Access-Control-Allow-Origin"] = origin
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=cors_headers)

            decision = limiter.check(f"public:{_client_ip(request)}")
            if not decision.allowed:
                return build_rate_limited_response(decision)
            public_key = _public_widget_key(path)
            if public_key is not None:
                widget_decision = limiter.check(f"public-key:{public_key}")
                if not widget_decision.allowed:
                    return build_rate_limited_response(widget_decision)
            response = await call_next(request)
            for key, value in cors_headers.items():
                response.headers[key] = value
            await _flush_usage(request, response)
            return response

        from modules.identity.supabase_auth import extract_bearer_jwt, verify_supabase_jwt

        bearer_jwt = extract_bearer_jwt(request)
        if bearer_jwt is not None:
            principal = await asyncio.to_thread(
                verify_supabase_jwt,
                bearer_jwt,
                secret=(
                    resolved_settings.supabase_jwt_secret.get_secret_value()
                    if resolved_settings.supabase_jwt_secret
                    else None
                ),
                supabase_url=resolved_settings.supabase_url,
            )
        else:
            presented_key = extract_presented_api_key(request)
            principal = await resolve_principal(
                presented_key=presented_key,
                session_token=request.cookies.get("vektor_session"),
                legacy_keys=valid_api_keys,
                allow_open=allow_open_access,
                dev_bypass=dev_bypass,
                session_factory=application.state.session_factory,
            )
        if principal is None:
            return build_unauthorized_response()
        request.state.principal = principal

        subject = f"user:{principal.tenant_id}:{principal.user_id}"
        decision = limiter.check(subject)
        if not decision.allowed:
            return build_rate_limited_response(decision)

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(decision.limit)
        response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
        await _flush_usage(request, response)
        return response

    application.middleware("http")(request_context_middleware)
    application.middleware("http")(security_headers_middleware)
    cors_origins = [o.strip() for o in resolved_settings.cors_origins.split(",") if o.strip()]
    # Added last so it is the outermost layer: security rejections must still carry
    # CORS headers, otherwise the browser reports an opaque network error instead of 401.
    if cors_origins:
        from fastapi.middleware.cors import CORSMiddleware

        application.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["authorization", "content-type", "x-api-key", "x-vektor-backend"],
        )

    application.include_router(auth_router.router)
    application.include_router(auth_router.me_router)
    application.include_router(prompts.router)
    application.include_router(chat.router)
    application.include_router(conversations.router)
    application.include_router(knowledge.router)
    application.include_router(usage.router)
    application.include_router(memory.router)
    application.include_router(admin.router)
    application.include_router(artifacts.router)
    application.include_router(providers.router)
    application.include_router(workflows.router)
    application.include_router(mcp.router)
    application.include_router(keys.router)
    application.include_router(widgets.router)
    application.include_router(public_chat.router)
    application.include_router(channels.router)
    application.include_router(channel_webhooks.router)
    application.include_router(inbox.router)
    application.include_router(evals.router)
    application.include_router(approvals.router)
    application.include_router(orgs.router)
    application.include_router(mcp_servers.router)

    @application.get("/health", tags=["system"])
    async def health_check() -> dict[str, str]:
        """Return basic service liveness status."""
        return {"status": "ok"}

    @application.get("/health/ready", tags=["system"])
    async def readiness_check(request: Request) -> JSONResponse:
        """Liveness says the process runs; readiness says it can actually answer a query.

        A deploy that cannot reach its database still answers /health, which is why the
        platform healthcheck and the uptime monitor should both point here.
        """
        engine = getattr(request.app.state, "db_engine", None)
        if engine is None:
            return JSONResponse(status_code=503, content={"status": "starting"})
        try:
            async with asyncio.timeout(READINESS_TIMEOUT_SECONDS):
                async with engine.connect() as connection:
                    await connection.execute(text("SELECT 1"))
        except (TimeoutError, SQLAlchemyError, OSError):
            return JSONResponse(
                status_code=503, content={"status": "degraded", "database": "unreachable"}
            )
        return JSONResponse(status_code=200, content={"status": "ready", "database": "ok"})

    return application


app = create_app()
