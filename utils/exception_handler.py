"""Global exception handler for capturing and logging all unhandled exceptions."""
import traceback
import asyncio
from typing import Optional
from fastapi import Request
from fastapi.responses import JSONResponse

from services.ai.error_analysis_service import sanitize_sensitive_data
from domain.error_logs import ErrorSource
from utils.client_ip import get_client_ip as client_ip_from_request


def get_client_ip(request: Request) -> str:
    """IP del cliente para el log de errores (misma regla que el rate limit)."""
    return client_ip_from_request(request)


def get_user_id_from_request(request: Request) -> Optional[str]:
    """Try to extract user ID from request context."""
    # Check if user_id was set in request state (by auth middleware)
    if hasattr(request.state, "user_id"):
        return request.state.user_id
    
    # Try to get from GraphQL context if available
    if hasattr(request.state, "context") and isinstance(request.state.context, dict):
        return request.state.context.get("user_id")
    
    return None


async def log_exception(
    request: Request,
    exc: Exception,
    status_code: int = 500
) -> str:
    """Log exception to database and trigger background analysis."""
    # Import here to avoid circular imports at module load time
    from core.sandbox import is_sandbox
    from repositories.error_log_repository import error_log_repo
    from services.ai.error_analysis_service import error_analysis_service

    # Errores de los tests E2E: ni se registran ni se analizan con IA.
    if is_sandbox():
        print(f"[E2E SANDBOX] {type(exc).__name__}: {exc}")
        return "e2e-sandbox"
    
    # Build stack trace
    stack_trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    sanitized_stack = sanitize_sensitive_data(stack_trace)

    # Extract request info
    error_data = {
        "error_type": type(exc).__name__,
        "error_message": str(exc),
        "stack_trace": sanitized_stack,
        "endpoint": str(request.url.path),
        "http_method": request.method,
        "client_ip": get_client_ip(request),
        "user_agent": request.headers.get("user-agent"),
        "user_id": get_user_id_from_request(request),
        "source": ErrorSource.BACKEND.value
    }

    # Save to database
    error_log = await error_log_repo.create(error_data)

    # Schedule background analysis (fire and forget)
    asyncio.create_task(
        error_analysis_service.analyze_and_update(error_log.id, error_data)
    )

    return error_log.id


async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """
    Global exception handler that captures all unhandled exceptions.
    Logs to MongoDB and triggers Claude analysis in background.
    """
    try:
        error_id = await log_exception(request, exc)
        
        return JSONResponse(
            status_code=500,
            content={
                "detail": "Error interno del servidor",
                "error_id": error_id,
                "code": "INTERNAL_SERVER_ERROR",
            }
        )
    except Exception as log_error:
        # If logging fails, still return error response
        print(f"Failed to log exception: {log_error}")
        return JSONResponse(
            status_code=500,
            content={"detail": "Error interno del servidor", "code": "INTERNAL_SERVER_ERROR"}
        )


# Mapeo status HTTP -> code estable, alineado con safe_codes de schema/extensions.py.
_ERROR_CODES_BY_STATUS = {
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
}


def error_code_for_status(status_code: int) -> str:
    """Codigo de error estable para un status HTTP (REST)."""
    code = _ERROR_CODES_BY_STATUS.get(status_code)
    if code:
        return code
    if status_code >= 500:
        return "INTERNAL_SERVER_ERROR"
    # Resto de 4xx (400, 404, 413...) usan el generico de validacion.
    return "VALIDATION_ERROR"


async def http_exception_handler(request: Request, exc) -> JSONResponse:
    """
    Handler for HTTPException that logs 5xx errors.
    4xx errors are not logged as they are typically client errors.
    """
    from fastapi import HTTPException
    
    if isinstance(exc, HTTPException):
        # Only log server errors (5xx)
        if exc.status_code >= 500:
            try:
                await log_exception(request, exc, exc.status_code)
            except Exception as log_error:
                print(f"Failed to log HTTP exception: {log_error}")
        
        content: dict = {"detail": exc.detail, "code": error_code_for_status(exc.status_code)}
        # Si el endpoint ya puso un code dentro de detail, se respeta (no se pisa).
        if isinstance(exc.detail, dict) and exc.detail.get("code"):
            content["code"] = exc.detail["code"]
        return JSONResponse(
            status_code=exc.status_code,
            content=content,
            headers=exc.headers,
        )
    
    # Fallback for non-HTTPException
    return await global_exception_handler(request, exc)
