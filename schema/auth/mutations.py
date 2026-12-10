"""GraphQL mutations for authentication."""

import re
from typing import Optional, Tuple

import strawberry
from graphql import GraphQLError
from strawberry.types import Info

from repositories import auth_repo, users_repo
from utils.auth import (
    create_access_token,
    get_apple_private_email,
    verify_apple,
    verify_google,
)
from utils.client_ip import get_client_ip
from utils.graphql_auth import apply_optional_jwt, require_auth
from utils.phone import normalize_phone
from utils.rate_limit import check_rate_limit, peek_rate_limit

TOO_MANY_ATTEMPTS = "Demasiados intentos. Espera un minuto y vuelve a probar."


def _ip(info: Info) -> str:
    ctx = info.context
    return get_client_ip(ctx.get("request") if isinstance(ctx, dict) else getattr(ctx, "request", None))


def _frenar(info: Info, limit_type: str) -> None:
    """Cuenta cada intento por IP (registro y login social)."""
    if not check_rate_limit(_ip(info), limit_type)[0]:
        raise Exception(TOO_MANY_ATTEMPTS)


def _login_bloqueado(ip: str, email: str) -> bool:
    return not (peek_rate_limit(f"{ip}|{email}", "login_fail_pair") and peek_rate_limit(ip, "login_fail_ip"))


def _registrar_fallo_login(ip: str, email: str) -> None:
    check_rate_limit(f"{ip}|{email}", "login_fail_pair")
    check_rate_limit(ip, "login_fail_ip")


# Patrón sencillo (sin dependencia de email-validator): algo@dominio.tld, sin espacios ni segundos @
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)+$")
MAX_EMAIL, MAX_NOMBRE, MIN_PASSWORD, MAX_PASSWORD, MAX_TELEFONO = 254, 100, 8, 128, 32


def _invalido(mensaje: str) -> GraphQLError:
    return GraphQLError(mensaje, extensions={"code": "VALIDATION_ERROR"})


def validar_registro(
    name: str, email: str, password: str, phone: Optional[str]
) -> Tuple[str, str, Optional[str]]:
    """Valida los datos del registro; devuelve (nombre, correo en minúsculas, teléfono normalizado).

    Solo el registro: el login no aplica estas reglas (hay cuentas con contraseñas más cortas).
    Se lanza el primer campo inválido, con un único mensaje.
    """
    name = (name or "").strip()
    if not name:
        raise _invalido("El nombre es obligatorio.")
    if len(name) > MAX_NOMBRE:
        raise _invalido(f"El nombre no puede superar {MAX_NOMBRE} caracteres.")
    email = (email or "").strip().lower()
    if len(email) > MAX_EMAIL or not _EMAIL_RE.match(email):
        raise _invalido("El correo electrónico no es válido.")
    password = password or ""
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise _invalido(
            f"La contraseña debe tener entre {MIN_PASSWORD} y {MAX_PASSWORD} caracteres."
        )
    phone = (phone or "").strip()
    if phone:
        normalizado = normalize_phone(phone) if len(phone) <= MAX_TELEFONO else None
        if not normalizado:
            raise _invalido("El teléfono no es válido. Usa el formato +53XXXXXXXX.")
        phone = normalizado
    return name, email, phone or None


from .types import (
    AppleLoginInput,
    AuthResponse,
    LoginInput,
    RegisterInput,
    SocialLoginInput,
    UserData,
)


@strawberry.type
class AuthMutation:
    @strawberry.mutation(description="Register a new user")
    async def register(
        self, info: Info, input: RegisterInput, jwt: Optional[str] = None
    ) -> AuthResponse:
        """Register a new user with email and password. Role is always 'customer'."""
        apply_optional_jwt(jwt, info)
        _frenar(info, "register_ip")
        # El correo se guarda en minúsculas y se busca sin distinguirlas: antes
        # «Ana@x.com» creaba una cuenta distinta de «ana@x.com»
        name, email, phone = validar_registro(input.name, input.email, input.password, input.phone)
        existing_user = await auth_repo.get_user_by_email(email)
        if existing_user:
            raise Exception("Email already registered")

        # Create new user - role is ALWAYS "customer", never from input
        user = await auth_repo.create_user(
            name=name,
            email=email,
            password=input.password,
            phone=phone,
            role="customer",  # Hardcoded - only changeable via DB
        )

        # Create access token with role
        access_token = create_access_token(
            data={"sub": user.email, "user_id": str(user.id), "role": user.role}
        )

        return AuthResponse(
            access_token=access_token,
            token_type="bearer",
            user=UserData(
                id=str(user.id),
                name=user.name,
                email=user.email,
                phone=user.phone,
                role=user.role,
                created_at=user.createdAt.isoformat(),
            ),
        )

    @strawberry.mutation(description="Login with email and password")
    async def login(
        self, info: Info, input: LoginInput, jwt: Optional[str] = None
    ) -> AuthResponse:
        """Login with email and password."""
        apply_optional_jwt(jwt, info)
        ip, email = _ip(info), input.email.strip().lower()
        # Solo los fallos gastan cupo: el login correcto de un usuario legítimo pasa salvo
        # que la IP o el par IP+correo ya hayan agotado el suyo.
        if _login_bloqueado(ip, email):
            raise Exception(TOO_MANY_ATTEMPTS)
        user = await auth_repo.authenticate_user(input.email.strip(), input.password)
        if not user:
            _registrar_fallo_login(ip, email)
            raise Exception("Invalid email or password")

        # Create access token with role
        access_token = create_access_token(
            data={"sub": user.email, "user_id": str(user.id), "role": user.role}
        )

        return AuthResponse(
            access_token=access_token,
            token_type="bearer",
            user=UserData(
                id=str(user.id),
                name=user.name,
                email=user.email,
                phone=user.phone,
                role=user.role,
                created_at=user.createdAt.isoformat(),
            ),
        )

    @strawberry.mutation(description="Login with Google")
    async def login_with_google(
        self, info: Info, input: SocialLoginInput, jwt: Optional[str] = None
    ) -> AuthResponse:
        """Login with Google ID token."""
        apply_optional_jwt(jwt, info)
        _frenar(info, "social_login_ip")
        # Verify token
        token_info = verify_google(input.id_token, input.nonce)

        # Create or update user
        user = await auth_repo.upsert_social_user(
            email=token_info["email"],
            provider="google",
            provider_user_id=token_info["sub"],
            name=token_info["name"],
        )

        # Create access token with role
        access_token = create_access_token(
            data={"sub": user.email, "user_id": str(user.id), "role": user.role}
        )

        return AuthResponse(
            access_token=access_token,
            token_type="bearer",
            user=UserData(
                id=str(user.id),
                name=user.name,
                email=user.email,
                phone=user.phone,
                role=user.role,
                created_at=user.createdAt.isoformat(),
            ),
        )

    @strawberry.mutation(description="Login with Apple")
    async def login_with_apple(
        self, info: Info, input: AppleLoginInput, jwt: Optional[str] = None
    ) -> AuthResponse:
        """Login with Apple Identity token."""
        apply_optional_jwt(jwt, info)
        _frenar(info, "social_login_ip")
        # Verify token
        token_info = verify_apple(input.identity_token, input.nonce)

        # Create or update user
        user = await auth_repo.upsert_social_user(
            email=token_info["email"],
            provider="apple",
            provider_user_id=token_info["sub"],
            name=(input.full_name or "").strip()[:100] or None,
            apple_private_email=get_apple_private_email(
                token_info.get("email"), token_info.get("is_private_email")
            ),
        )

        # Create access token with role
        access_token = create_access_token(
            data={"sub": user.email, "user_id": str(user.id), "role": user.role}
        )

        return AuthResponse(
            access_token=access_token,
            token_type="bearer",
            user=UserData(
                id=str(user.id),
                name=user.name,
                email=user.email,
                phone=user.phone,
                role=user.role,
                created_at=user.createdAt.isoformat(),
            ),
        )

    @strawberry.mutation(description="Invalida todos los tokens ya emitidos del usuario (cierra sesión en todos los dispositivos)")
    async def logout_all_sessions(self, info: Info, jwt: str) -> bool:
        user_id = require_auth(jwt, info)
        return await users_repo.bump_token_version(user_id)
