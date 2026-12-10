"""Rate limiting configuration using Redis."""
import redis
import threading
import time
from typing import Optional
from fastapi import Request, HTTPException
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded

# In-memory fallback counters used when Redis is unavailable.
# Keys encode the minute window so old entries never produce false positives.
_memory_fallback: dict[str, int] = {}
_memory_lock = threading.Lock()

from core.config import settings
from utils.auth import decode_access_token
from utils.client_ip import get_client_ip


# =============================================================================
# Rate Limit Definitions (requests per minute)
# =============================================================================

RATE_LIMITS = {
    "auth": 5,           # Login/register - by IP
    "graphql": 40,       # General GraphQL queries
    "graphql_anon": 30,  # GraphQL without auth
    "uploads": 6,        # File uploads
    "search": 10,        # Vector search (expensive)
    "menu_search": 30,   # Menu (OCR text) search: indexed Mongo query, cheap
    "ai": 2,             # AI Assistant (very expensive)
    # Login por GraphQL: solo cuentan los FALLOS (un login correcto no gasta cupo ni se
    # bloquea por fallos ajenos hasta el tope). Por IP+correo (frena probar contraseñas
    # de una cuenta; un tercero con la misma IP CGNAT no bloquea a otros correos) y por IP
    # con más margen (muchos clientes salen por la misma IP de la operadora).
    "login_fail_pair": 8,   # 8 fallos/min por IP+correo
    "login_fail_ip": 60,    # 60 fallos/min por IP
    # Registro y login social (cuentan cada intento, no hay "fallo" que distinguir).
    "register_ip": 20,
    "social_login_ip": 60,
    # Mutaciones de dinero/pedidos, por usuario: topes muy por encima del uso real.
    "orders_write": 20,     # createOrder, cancelOrder
    "payments_write": 30,   # initiatePayment, confirmPaymentSent
}

# For slowapi decorators (REST endpoints)
RATE_LIMIT_AUTH = "5/minute"
RATE_LIMIT_UPLOADS = "6/minute"


# =============================================================================
# Redis Client
# =============================================================================

redis_client: Optional[redis.Redis] = None

# Si Redis no responde al arrancar (o se cae), cada instancia cuenta en memoria; se
# reintenta la conexión en segundo plano como mucho cada REDIS_RETRY_INTERVAL_S.
REDIS_RETRY_INTERVAL_S = 30
_next_redis_retry = time.monotonic() + REDIS_RETRY_INTERVAL_S
_retry_lock = threading.Lock()


def _connect_redis() -> redis.Redis:
    # Timeouts cortos: un host caído no puede colgar el arranque ni el hilo de reintento.
    client = redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    client.ping()
    return client


def init_redis() -> bool:
    """Initialize Redis connection. Returns True if successful."""
    global redis_client
    try:
        redis_client = _connect_redis()
        print(f"✓ Rate limiter connected to Redis")
        return True
    except Exception as e:
        print(f"⚠ Redis not available: {type(e).__name__}")
        redis_client = None
        return False


def _reconnect_redis() -> None:
    global redis_client
    try:
        client = _connect_redis()
    except Exception as e:
        print(f"⚠ Redis sigue sin responder: {type(e).__name__}")
        return
    if redis_client is None:
        redis_client = client
        print("✓ Rate limiter reconnected to Redis")


def _schedule_redis_retry() -> Optional[threading.Thread]:
    """Lanza (como mucho una vez por intervalo) un reintento en un hilo aparte.

    No bloquea la petición ni lanza: mientras Redis no responda se sigue en memoria.
    Devuelve el hilo si lo lanzó (para los tests).
    """
    global _next_redis_retry
    try:
        now = time.monotonic()
        with _retry_lock:
            if redis_client is not None or now < _next_redis_retry:
                return None
            _next_redis_retry = now + REDIS_RETRY_INTERVAL_S
        thread = threading.Thread(target=_reconnect_redis, daemon=True)
        thread.start()
        return thread
    except Exception:
        return None


# Initialize on module load
_redis_available = init_redis()


def get_redis_status() -> dict:
    """Get Redis connection status for diagnostics."""
    global redis_client
    if redis_client is None:
        return {"connected": False, "error": "Not initialized"}
    try:
        redis_client.ping()
        info = redis_client.info("server")
        return {
            "connected": True,
            "version": info.get("redis_version"),
        }
    except Exception as e:
        # El texto del error puede llevar la URL con la contraseña: solo el tipo
        return {"connected": False, "error": type(e).__name__}


# =============================================================================
# GraphQL Rate Limiting
# =============================================================================

def _get_rate_limit_key(identifier: str, limit_type: str) -> str:
    """Generate Redis key for rate limiting."""
    minute = int(time.time() // 60)
    return f"ratelimit:{limit_type}:{identifier}:{minute}"


def check_rate_limit(identifier: str, limit_type: str) -> tuple[bool, int]:
    """
    Check if request is within rate limit.
    
    Args:
        identifier: User ID or IP address
        limit_type: One of 'graphql', 'search', 'ai', etc.
        
    Returns:
        Tuple of (allowed: bool, current_count: int)
    """
    global redis_client

    limit = RATE_LIMITS.get(limit_type, 30)
    key = _get_rate_limit_key(identifier, limit_type)

    if redis_client is None:
        _schedule_redis_retry()
        return _check_memory_fallback(key, limit)
    
    try:
        current = redis_client.get(key)
        current_count = int(current) if current else 0

        if current_count >= limit:
            return False, current_count

        # Increment counter
        pipe = redis_client.pipeline()
        pipe.incr(key)
        pipe.expire(key, 60)  # Expire after 1 minute
        pipe.execute()

        return True, current_count + 1
    except Exception as e:
        print(f"Rate limit check error: {e}")
        return _check_memory_fallback(key, limit)


def _check_memory_fallback(key: str, limit: int) -> tuple[bool, int]:
    """
    In-memory rate limit fallback used when Redis is unavailable or errors.

    Keys already encode the current minute window (via _get_rate_limit_key),
    so stale entries from previous minutes are harmless — they live under
    different keys and are purged lazily on each call.
    """
    current_minute = int(time.time() // 60)

    with _memory_lock:
        # Purge keys that belong to a previous minute window
        stale = [k for k in _memory_fallback
                 if not k.endswith(f":{current_minute}")]
        for k in stale:
            del _memory_fallback[k]

        count = _memory_fallback.get(key, 0)
        if count >= limit:
            return False, count
        _memory_fallback[key] = count + 1
        return True, count + 1


def peek_rate_limit(identifier: str, limit_type: str) -> bool:
    """True si aún queda cupo en la ventana actual. No consume (check_rate_limit sí)."""
    limit = RATE_LIMITS.get(limit_type, 30)
    key = _get_rate_limit_key(identifier, limit_type)
    if redis_client is not None:
        try:
            return int(redis_client.get(key) or 0) < limit
        except Exception as e:
            print(f"Rate limit peek error: {e}")
    else:
        _schedule_redis_retry()
    with _memory_lock:
        return _memory_fallback.get(key, 0) < limit


def get_identifier_from_context(info) -> str:
    """Extract user ID or IP from Strawberry context."""
    context = info.context
    
    # Try user_id first (authenticated)
    user_id = context.get("user_id")
    if user_id:
        return f"user:{user_id}"
    
    # Sin usuario: por IP. Nunca el X-Forwarded-For del cliente (falsificable:
    # rotándolo se saltaba el límite); ver utils/client_ip.py. Las subscriptions
    # traen el WebSocket en lugar del request.
    request = context.get("request") or context.get("websocket")
    return f"ip:{get_client_ip(request)}"


def rate_limit_graphql(info, limit_type: str = "graphql"):
    """
    Check rate limit for GraphQL operations.
    Raises Exception if limit exceeded.
    
    Usage in resolver:
        rate_limit_graphql(info, "search")
    """
    identifier = get_identifier_from_context(info)
    allowed, count = check_rate_limit(identifier, limit_type)
    
    if not allowed:
        limit = RATE_LIMITS.get(limit_type, 30)
        raise Exception(f"Rate limit exceeded ({limit}/min). Try again later.")


# =============================================================================
# REST Rate Limiting (slowapi)
# =============================================================================

def get_user_or_ip(request: Request) -> str:
    """Get rate limit key: user_id if authenticated, IP otherwise."""
    auth_header = request.headers.get("Authorization") or ""
    scheme, _, token = auth_header.partition(" ")
    # El esquema no distingue mayusculas: la app iOS manda "bearer <jwt>" (el
    # token_type que devuelve el login) y con "Bearer " estricto caia al limite
    # por IP, compartido entre todos los usuarios detras de la misma NAT.
    if scheme.lower() == "bearer" and token.strip():
        payload = decode_access_token(token.strip())
        if payload and "user_id" in payload:
            return f"user:{payload['user_id']}"
    
    # Misma IP que el rate limit de GraphQL. get_remote_address de slowapi
    # (request.client.host) detrás del edge de Railway suele ser la IP del
    # proxy, compartida por todos los clientes.
    return f"ip:{get_client_ip(request)}"


# Create limiter for REST endpoints
limiter = Limiter(
    key_func=get_user_or_ip,
    storage_uri=settings.redis_url if _redis_available else None,
    default_limits=["20/minute"]
)


def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded):
    """Custom handler for rate limit exceeded errors."""
    return JSONResponse(
        status_code=429,
        content={
            "error": "rate_limit_exceeded",
            "code": "RATE_LIMITED",
            "message": "Demasiadas solicitudes. Intenta de nuevo más tarde.",
            "retry_after": exc.detail
        }
    )
