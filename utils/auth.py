"""Authentication utilities for password hashing and JWT tokens."""

import secrets
from datetime import datetime, timedelta
from hashlib import sha256
from typing import List, Optional, Union

import bcrypt
from bson import ObjectId
from fastapi import HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt

from core.config import settings
from core.sandbox import is_sandbox, sandbox_jwt_secret
from utils.token_version import sesion_vigente, version_actual

# JWT configuration
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 30  # 30 days

# Social Login Imports
try:
    import jwt
    import requests
    from fastapi import Header, HTTPException
    from google.auth.transport import requests as grequests
    from google.oauth2 import id_token
except ImportError:
    # Fallback or allow validation to fail if libs missing
    pass

# Apple Configuration
APPLE_KEYS_URL = "https://appleid.apple.com/auth/keys"
APPLE_ISS = "https://appleid.apple.com"
_apple_keys_cache = []

# bcrypt input limit
MAX_BCRYPT_BYTES = 72


def _get_jwt_secret() -> str:
    """Return JWT secret from settings, raising if missing."""
    secret = settings.jwt_secret
    if not secret:
        raise RuntimeError("JWT_SECRET is not configured")
    if is_sandbox():
        # Tokens del sandbox E2E aislados de los de produccion en ambos sentidos.
        return sandbox_jwt_secret(secret)
    return secret


def _get_apple_audiences() -> Union[str, List[str]]:
    """Return Apple audiences, supporting comma-separated env values."""
    raw_audience = settings.apple_allowed_audiences or settings.apple_client_id
    if not isinstance(raw_audience, str):
        return raw_audience

    parts = [part.strip() for part in raw_audience.split(",") if part.strip()]
    if len(parts) <= 1:
        return parts[0] if parts else raw_audience
    return parts


def _get_google_audiences() -> Union[str, List[str]]:
    """Return Google audiences, supporting comma-separated env values."""
    raw_audience = settings.google_client_id
    if not isinstance(raw_audience, str):
        return raw_audience

    parts = [part.strip() for part in raw_audience.split(",") if part.strip()]
    if len(parts) <= 1:
        return parts[0] if parts else raw_audience
    return parts


def get_apple_private_email(
    email: Optional[str], is_private_email: Optional[bool]
) -> Optional[str]:
    """Return Apple relay email only when claim indicates it is private."""
    if is_private_email is True and isinstance(email, str) and email.strip():
        return email.strip()
    return None


def _prepare_password(password: str) -> bytes:
    """
    Prepare password for bcrypt hashing, ensuring it fits within the 72-byte limit.

    If the password exceeds 72 bytes, SHA-256 is applied first to create a
    fixed-length 64-character hex digest that safely fits within bcrypt's limit.
    This allows passwords of any length to be securely hashed.

    Args:
        password: The plain text password to prepare.

    Returns:
        bytes: Password bytes ready for bcrypt hashing (guaranteed ≤ 72 bytes).
    """
    if not isinstance(password, str):
        raise ValueError("password must be a string")

    raw_bytes = password.encode("utf-8")
    if len(raw_bytes) <= MAX_BCRYPT_BYTES:
        return raw_bytes

    digest = sha256(raw_bytes).hexdigest()
    return digest.encode("ascii")


def hash_password(password: str) -> str:
    """
    Hash a password using bcrypt with automatic SHA-256 preprocessing for long passwords.

    Returns:
        str: The bcrypt hash (60 characters starting with $2b$).
    """
    prepared = _prepare_password(password)
    hashed = bcrypt.hashpw(prepared, bcrypt.gensalt())
    return hashed.decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """
    Verify a password against its bcrypt hash.
    """
    if plain_password is None or hashed_password is None:
        return False

    try:
        hashed_bytes = hashed_password.encode("utf-8")
    except AttributeError:
        return False

    try:
        prepared = _prepare_password(plain_password)
        return bcrypt.checkpw(prepared, hashed_bytes)
    except Exception:
        return False


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """Create a JWT access token."""

    def _json_safe(value):
        if isinstance(value, ObjectId):
            return str(value)
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, dict):
            return {k: _json_safe(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [_json_safe(v) for v in value]
        return value

    to_encode = _json_safe(data.copy())
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode.update({"exp": expire})
    if to_encode.get("user_id") and "tv" not in to_encode:
        # Versión de sesión para poder revocar el token (utils/token_version.py); lectura
        # fresca: la caché de otro worker podría llevar una versión vieja. Sin Mongo, sin `tv`.
        tv = version_actual(to_encode["user_id"], fresca=True)
        if tv is not None:
            to_encode["tv"] = tv
    encoded_jwt = jwt.encode(to_encode, _get_jwt_secret(), algorithm=ALGORITHM)
    return encoded_jwt


def decode_access_token(token: str) -> Optional[dict]:
    """Decode and validate a JWT access token."""
    try:
        payload = jwt.decode(token, _get_jwt_secret(), algorithms=[ALGORITHM])
        return payload
    except Exception:
        return None


def verify_google(id_token_str: str, nonce: str = None) -> dict:
    """Verify Google ID token."""
    try:
        claims = id_token.verify_oauth2_token(
            id_token_str, grequests.Request(), audience=_get_google_audiences()
        )
    except ValueError as e:
        raise HTTPException(status_code=401, detail=f"Invalid Google token: {str(e)}")

    if nonce and claims.get("nonce") != nonce:
        raise HTTPException(status_code=401, detail="Invalid nonce")

    return {
        "sub": claims["sub"],
        "email": claims["email"],
        "name": claims.get("name", claims["email"].split("@")[0]),
        "picture": claims.get("picture"),
    }


def get_apple_keys():
    """Fetch Apple public keys with caching."""
    global _apple_keys_cache
    if not _apple_keys_cache:
        # simple caching
        try:
            response = requests.get(APPLE_KEYS_URL, timeout=5)
            if response.status_code == 200:
                _apple_keys_cache = response.json().get("keys", [])
        except Exception:
            pass
    return _apple_keys_cache


def verify_apple(identity_token: str, nonce: str = None) -> dict:
    """Verify Apple Identity Token."""
    keys = get_apple_keys()
    try:
        header = jwt.get_unverified_header(identity_token)
        key = next((k for k in keys if k.get("kid") == header.get("kid")), None)

        if not key:
            # Force refresh keys
            global _apple_keys_cache
            _apple_keys_cache = []
            keys = get_apple_keys()
            key = next((k for k in keys if k.get("kid") == header.get("kid")), None)
            if not key:
                raise Exception("Apple key not found")

        rsa_key = jwt.algorithms.RSAAlgorithm.from_jwk(key)
        claims = jwt.decode(
            identity_token,
            rsa_key,
            algorithms=[header["alg"]],
            audience=_get_apple_audiences(),
            issuer=APPLE_ISS,
        )
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Invalid Apple token: {str(e)}")

    if nonce and claims.get("nonce") != nonce:
        raise HTTPException(status_code=401, detail="Invalid nonce")

    return {
        "sub": claims["sub"],
        "email": claims.get("email"),
        "is_private_email": claims.get("is_private_email"),
    }


def get_current_user_id_from_header(
    authorization: Optional[str] = Header(None),
) -> Optional[str]:
    """Extract user_id from Authorization header."""
    if not authorization:
        return None
    try:
        scheme, token = authorization.split()
        if scheme.lower() != "bearer":
            return None
        payload = decode_access_token(token)
        if not payload or not sesion_vigente(payload):
            return None
        return payload.get("user_id")
    except Exception:
        return None


def require_admin_user_from_header(
    authorization: Optional[str] = Header(None),
) -> str:
    """JWT de usuario con rol admin para endpoints REST; devuelve su user_id.

    Equivalente REST de `require_role(jwt, info, ["admin"])`: lo usan los
    endpoints que llaman las herramientas de admin con la sesion del usuario
    (p. ej. la web de tutoriales), no con la clave estatica ADMIN_API_KEY.
    401 si falta el token o no es valido; 403 si el rol no es admin.
    """
    if not authorization:
        raise HTTPException(status_code=401, detail="No autorizado")
    try:
        scheme, token = authorization.split()
    except ValueError:
        raise HTTPException(status_code=401, detail="No autorizado")
    if scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="No autorizado")
    payload = decode_access_token(token)
    if not payload or not payload.get("user_id") or not sesion_vigente(payload):
        raise HTTPException(status_code=401, detail="No autorizado")
    from utils.roles_vigentes import rol_vigente

    if rol_vigente(payload["user_id"], payload.get("role")) != "admin":
        raise HTTPException(
            status_code=403, detail="Se requiere rol de administrador"
        )
    return payload["user_id"]


_admin_bearer = HTTPBearer(auto_error=False)


def require_admin_api_key(
    credentials: Optional[HTTPAuthorizationCredentials] = Security(_admin_bearer),
) -> None:
    """Verify the static admin API key for admin-only REST endpoints.

    Same scheme the other admin routers use (api/endpoints/admin_payouts.py,
    admin_tests.py), shared here so new admin endpoints don't each grow their
    own copy. Fails closed: if no key is configured the endpoint is unusable
    rather than open.

    Note this is for machine/ops callers. Panel Admin authenticates with a user
    JWT instead and goes through GraphQL (require_role), because embedding a
    static key in a distributed app would let anyone extract it.
    """
    key = settings.admin_api_key
    if not key:
        raise HTTPException(
            status_code=503,
            detail="Admin API key not configured on server.",
        )
    if not credentials or not secrets.compare_digest(credentials.credentials, key):
        raise HTTPException(status_code=401, detail="Invalid or missing admin token.")
