"""GraphQL auth helpers."""
from typing import Optional

from strawberry.types import Info
from graphql import GraphQLError

from utils.auth import decode_access_token
from utils.roles_vigentes import rol_vigente
from utils.token_version import sesion_vigente


def apply_optional_jwt(jwt: Optional[str], info: Info) -> Optional[str]:
    """Validate optional JWT and store user_id in context."""
    if not jwt:
        return None

    payload = decode_access_token(jwt)
    if not payload or "user_id" not in payload:
        raise GraphQLError("Invalid JWT", extensions={"code": "UNAUTHENTICATED"})
    if not sesion_vigente(payload):
        raise GraphQLError("Sesión caducada", extensions={"code": "UNAUTHENTICATED"})

    user_id = payload.get("user_id")
    role = rol_vigente(user_id, payload.get("role"))
    if isinstance(info.context, dict):
        info.context["user_id"] = user_id
        info.context["user_role"] = role
    else:
        info.context.user_id = user_id
        info.context.user_role = role
    return user_id


def require_auth(jwt: Optional[str], info: Info) -> str:
    """Require valid JWT authentication. Raises if not authenticated."""
    user_id = apply_optional_jwt(jwt, info)
    if not user_id:
        raise GraphQLError("Autenticación requerida", extensions={"code": "UNAUTHENTICATED"})
    return user_id


def require_role(jwt: Optional[str], info: Info, allowed_roles: list[str]) -> str:
    """
    Require valid JWT with specific role(s).
    
    Args:
        jwt: JWT token
        info: Strawberry Info context
        allowed_roles: List of allowed roles (e.g., ["admin", "manager"])
    
    Returns:
        user_id if authorized
        
    Raises:
        Exception if not authenticated or role not allowed
    """
    user_id = require_auth(jwt, info)
    user_role = info.context.get("user_role")
    
    if user_role not in allowed_roles:
        raise GraphQLError(f"Acceso denegado. Se requiere rol: {', '.join(allowed_roles)}", extensions={"code": "FORBIDDEN"})
    
    return user_id
