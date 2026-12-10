import logging
from contextlib import suppress
from typing import Optional, Union

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from slowapi.errors import RateLimitExceeded
from starlette.websockets import WebSocket
from strawberry.fastapi import BaseContext, GraphQLRouter
from strawberry.fastapi.handlers.graphql_ws_handler import (
    GraphQLWSHandler as FastAPIGraphQLWSHandler,
)

from api import router
from clients import lifespan
from core.config import settings
from core.sandbox import SANDBOX_HEADER, SANDBOX_RESPONSE_HEADER
from core.sandbox import activate as activate_sandbox
from core.sandbox import deactivate as deactivate_sandbox
from core.sandbox import key_matches as sandbox_key_matches
from schema import schema
from services.payments.enabled_methods import ENABLED_PAYMENT_METHOD_TYPES
from utils.dataloaders import create_dataloaders
from utils.exception_handler import global_exception_handler, http_exception_handler
from utils.rate_limit import get_redis_status, limiter, rate_limit_exceeded_handler

# Configure logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


# FastAPI application with lifespan for all clients
# Disable docs in production for security
is_development = settings.environment == "development"


def verificar_secreto_trondealer() -> None:
    """Sin TRONDEALER_WEBHOOK_SECRET el webhook rechaza todo (falla cerrado).

    TronDealer está dormido: solo se aborta el arranque si "usdt" está habilitado;
    si no, un log CRITICAL basta para no tumbar producción por algo que hoy no se usa.
    """
    if settings.trondealer_webhook_secret:
        return
    if "usdt" in ENABLED_PAYMENT_METHOD_TYPES:
        raise RuntimeError("TRONDEALER_WEBHOOK_SECRET es obligatorio con usdt habilitado")
    if not is_development:
        logger.critical(
            "TRONDEALER_WEBHOOK_SECRET no está definido: el webhook de TronDealer "
            "rechazará todas las peticiones hasta configurarlo"
        )


verificar_secreto_trondealer()
app = FastAPI(
    title="Llego Backend",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if is_development else None,
    redoc_url="/redoc" if is_development else None,
    openapi_url="/openapi.json" if is_development else None,
)

# Add rate limiter to app state
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)

# Add global exception handlers for error logging
app.add_exception_handler(Exception, global_exception_handler)
app.add_exception_handler(HTTPException, http_exception_handler)

@app.exception_handler(RequestValidationError)
async def request_validation_error_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors()), "code": "VALIDATION_ERROR"})

# CORS configuration
# Mobile apps (iOS/Android) don't need CORS - they make native requests
# Only web origins need to be whitelisted
app.add_middleware(GZipMiddleware, minimum_size=200)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


# Body size limit middleware — reject oversized JSON bodies before they are
# buffered into RAM. Upload endpoints are excluded because they enforce their
# own per-type limits via streaming chunk validation.
MAX_JSON_BODY_BYTES = 1 * 1024 * 1024  # 1 MB


@app.middleware("http")
async def limit_body_size(request: Request, call_next):
    if not request.url.path.startswith("/upload"):
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > MAX_JSON_BODY_BYTES:
                    from fastapi.responses import JSONResponse
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "Request body too large. Maximum 1 MB."},
                    )
            except ValueError:
                pass
    return await call_next(request)


@app.middleware("http")
async def e2e_sandbox(request: Request, call_next):
    """Activa el sandbox E2E si la peticion trae la clave (ver core/sandbox.py).

    Con header y clave invalida (o sandbox deshabilitado) responde 403: nunca
    deja que una peticion de tests caiga en produccion.
    """
    provided = request.headers.get(SANDBOX_HEADER)
    if provided is None:
        return await call_next(request)
    if not sandbox_key_matches(provided):
        return JSONResponse(
            status_code=403,
            content={"detail": "Sandbox E2E deshabilitado o clave invalida"},
        )
    token = activate_sandbox()
    try:
        response = await call_next(request)
    except Exception as exc:  # noqa: BLE001
        # Se responde aqui: si la excepcion saliera de este middleware, el
        # handler global la registraria en la BD de PRODUCCION (el sandbox ya
        # estaria desactivado).
        logger.error(f"[E2E SANDBOX] Error no controlado: {exc}", exc_info=True)
        response = JSONResponse(
            status_code=500, content={"detail": f"Error interno (sandbox E2E): {exc}"}
        )
    finally:
        deactivate_sandbox(token)
    response.headers[SANDBOX_RESPONSE_HEADER] = "1"
    return response


# Request logging middleware
@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Log every HTTP request."""
    logger.info(f"📨 Incoming request: {request.method} {request.url.path}")
    try:
        response = await call_next(request)
        logger.info(f"✅ Request completed: {request.method} {request.url.path} - Status: {response.status_code}")
        return response
    except Exception as e:
        logger.error(f"❌ Request failed: {request.method} {request.url.path} - Error: {e}", exc_info=True)
        raise


class CustomContext(BaseContext):
    """Custom GraphQL context with DataLoaders and auth info.

    Supports both HTTP (Request/Response) and WebSocket connections.
    """

    def __init__(
        self,
        request: Optional[Request] = None,
        response: Optional[Response] = None,
        websocket: Optional[WebSocket] = None,
    ):
        super().__init__()
        self.request = request
        self.response = response
        self.websocket = websocket
        self.user_id: Optional[str] = None
        self.user_role: Optional[str] = None
        # Add DataLoaders as attributes
        for key, value in create_dataloaders().items():
            setattr(self, key, value)

    def get(self, key: str, default=None):
        """Provide dict-like get access for backward compatibility."""
        return getattr(self, key, default)


async def get_graphql_context(request=None, response=None, websocket=None) -> CustomContext:
    """Provide a custom context for resolvers with DataLoaders.

    Supports both HTTP (request/response) and WebSocket connections.
    Strawberry will inject the appropriate parameters based on connection type.
    """
    # Determine if request is actually a WebSocket
    if isinstance(request, WebSocket):
        websocket = request
        request = None

    return CustomContext(
        request=request,
        response=response,
        websocket=websocket
    )


class SafeGraphQLWSHandler(FastAPIGraphQLWSHandler):
    """Guard against duplicated/stale STOP messages in legacy graphql-ws protocol."""

    async def cleanup_operation(self, operation_id: str) -> None:
        subscription = self.subscriptions.get(operation_id)
        if not subscription:
            # Client can send STOP after the operation was already closed.
            return

        await subscription.aclose()
        self.subscriptions.pop(operation_id, None)

        task = self.tasks.get(operation_id)
        if task:
            task.cancel()
            with suppress(BaseException):
                await task
            self.tasks.pop(operation_id, None)


# Mount GraphQL router
# GraphiQL is disabled in production for security
graphql_app = GraphQLRouter(
    schema,
    graphql_ide="graphiql" if is_development else None,
    context_getter=get_graphql_context,
)
graphql_app.graphql_ws_handler_class = SafeGraphQLWSHandler
app.include_router(graphql_app, prefix="/graphql")

# Mount REST API router
app.include_router(router)


@app.get("/")
def read_root():
    """Health check endpoint."""
    return {"status": "ok", "message": "Llego Backend con FastAPI y GraphQL listo"}


@app.get("/health/redis")
def health_redis():
    """Redis connection status (for debugging rate limiting)."""
    return get_redis_status()


@app.get("/graphql/schema", response_class=PlainTextResponse)
def graphql_schema_sdl() -> str:
    """Returns the GraphQL schema in SDL format (plain text)."""
    return schema.as_str()


@app.get("/graphql/schema.graphql")
def graphql_schema_download():
    """Forces download of the GraphQL schema as a .graphql file."""
    sdl = schema.as_str()
    return Response(
        content=sdl,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="schema.graphql"'},
    )


if __name__ == "__main__":
    # Run the app with: python main.py
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
