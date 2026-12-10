"""REST API routes - Only essential endpoints that can't be done via GraphQL."""

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from core.config import settings
from repositories import auth_repo
from utils.s3 import _s3_object_exists, generate_presigned_url
from services.payments import validate_payment_image_with_transfer_id
from utils.auth import create_access_token, get_current_user_id_from_header
from utils.rate_limit import RATE_LIMIT_AUTH, RATE_LIMIT_UPLOADS, limiter

from .endpoints.admin_payouts import router as admin_payouts_router
from .endpoints.admin_tests import router as admin_tests_router
from .endpoints.apple_auth import router as apple_auth_router
from .endpoints.device_tokens import router as device_tokens_router
from .endpoints.e2e_sandbox import router as e2e_sandbox_router
from .endpoints.error_logs import router as error_logs_router
from .endpoints.kyc import router as kyc_router
from .endpoints.legal import router as legal_router
from .endpoints.product_detection import router as product_detection_router
from .endpoints.push_notifications import router as push_notifications_router
# DESACTIVADO-QVAPAY: from .endpoints.qvapay_webhooks import router as qvapay_webhooks_router
from .endpoints.shortcuts import router as shortcuts_router
# DESACTIVADO-STRIPE: from .endpoints.stripe_payments import router as stripe_router
from .endpoints.trondealer_webhooks import router as trondealer_webhooks_router
from .endpoints.uploads import router as uploads_router
from .endpoints.users import router as users_router

router = APIRouter()
router.include_router(uploads_router)
router.include_router(apple_auth_router)
router.include_router(error_logs_router)
router.include_router(kyc_router)
router.include_router(device_tokens_router)
router.include_router(push_notifications_router)
router.include_router(users_router)
# DESACTIVADO-STRIPE: router.include_router(stripe_router)
router.include_router(product_detection_router)
router.include_router(shortcuts_router)
# DESACTIVADO-QVAPAY: router.include_router(qvapay_webhooks_router)
router.include_router(trondealer_webhooks_router)
router.include_router(admin_payouts_router)
router.include_router(admin_tests_router)
router.include_router(e2e_sandbox_router)  # solo responde dentro del sandbox E2E
router.include_router(legal_router)


# =============================================================================
# Server Time
# =============================================================================


@router.get("/time", tags=["Utilities"])
async def server_time():
    """
    Returns the current server UTC time as an ISO 8601 string with Z suffix.
    Use this to calculate the offset between server and device clock, so that
    deadline countdowns are accurate regardless of device clock skew.

    Response:
        { "utc": "2026-04-20T18:41:45.123456Z" }
    """
    return {"utc": datetime.now(timezone.utc).isoformat()}


# =============================================================================
# Authentication Models (for development endpoints)
# =============================================================================


class RegisterRequest(BaseModel):
    name: str
    email: str
    password: str
    phone: Optional[str] = None


class LoginRequest(BaseModel):
    email: str
    password: str


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict


class PaymentValidationResponse(BaseModel):
    matched: bool
    message: str
    detected_transfer_id: str
    extracted_data: dict
    saved_payment: Optional[dict] = None


# =============================================================================
# Authentication Endpoints (Development Only)
# Production uses GraphQL: loginWithGoogle, loginWithApple
# =============================================================================


@router.post(
    "/auth/register", response_model=AuthResponse, tags=["Authentication (Dev)"]
)
@limiter.limit(RATE_LIMIT_AUTH)
async def register(request: Request, data: RegisterRequest):
    """
    [DEV ONLY] Register with email/password.
    Production: Use GraphQL loginWithGoogle or loginWithApple.
    """
    if settings.environment != "development":
        raise HTTPException(status_code=404, detail="Not found")

    existing_user = await auth_repo.get_user_by_email(data.email)
    if existing_user:
        raise HTTPException(status_code=400, detail="Email already registered")

    user = await auth_repo.create_user(
        name=data.name,
        email=data.email,
        password=data.password,
        phone=data.phone,
        role="customer",
    )

    access_token = create_access_token(
        data={"sub": user.email, "user_id": user.id, "role": user.role}
    )

    return AuthResponse(
        access_token=access_token,
        user={
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "phone": user.phone,
            "role": user.role,
            "createdAt": user.createdAt.isoformat(),
        },
    )


@router.post("/auth/login", response_model=AuthResponse, tags=["Authentication (Dev)"])
@limiter.limit(RATE_LIMIT_AUTH)
async def login(request: Request, data: LoginRequest):
    """
    [DEV ONLY] Login with email/password.
    Production: Use GraphQL loginWithGoogle or loginWithApple.
    """
    if settings.environment != "development":
        raise HTTPException(status_code=404, detail="Not found")

    user = await auth_repo.authenticate_user(data.email, data.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    access_token = create_access_token(
        data={"sub": user.email, "user_id": user.id, "role": user.role}
    )

    return AuthResponse(
        access_token=access_token,
        user={
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "phone": user.phone,
            "role": user.role,
            "createdAt": user.createdAt.isoformat(),
        },
    )


# =============================================================================
# Payment Validation Endpoint
# =============================================================================


@router.post(
    "/payments/validate",
    response_model=PaymentValidationResponse,
    tags=["Payments"],
)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def validate_payment_image(
    request: Request,
    transfer_id: str = Form(
        ..., description="ID de transferencia proporcionado por el cliente"
    ),
    file: UploadFile = File(..., description="Captura del SMS bancario"),
    user_id: Optional[str] = Depends(get_current_user_id_from_header),
):
    """Validate a payment image using Gemini OCR.

    Requiere JWT y tiene rate limit por usuario: cada llamada ejecuta OCR con
    Gemini (coste por peticion) y, si el id coincide, guarda un registro de
    pago. Lo llama la app iOS desde la hoja de transferencia, con sesion.
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    try:
        file_bytes = await file.read()
        content_type = file.content_type or "image/jpeg"
        result = await validate_payment_image_with_transfer_id(
            file_bytes=file_bytes,
            content_type=content_type,
            transfer_id=transfer_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail="Error al procesar la imagen"
        ) from exc

    return PaymentValidationResponse(
        matched=result.matched,
        message=result.message,
        detected_transfer_id=result.detected_transfer_id,
        extracted_data=result.extracted_data.model_dump(),
        saved_payment=(
            result.saved_payment.model_dump(by_alias=True)
            if result.saved_payment
            else None
        ),
    )


# =============================================================================
# App Downloads
# =============================================================================


APK_UNIVERSAL = "apps/llego.apk"
# Un APK por arquitectura (splits.abi de LlegoApk): ~10 MB menos que el universal
APK_POR_ABI = {abi: f"apps/llego-{abi}.apk" for abi in ("arm64-v8a", "armeabi-v7a")}


def clave_apk(abi: Optional[str], existe) -> str:
    """APK de esa arquitectura si está subido; si no, el universal (sirve en cualquier teléfono)."""
    clave = APK_POR_ABI.get((abi or "").strip())
    return clave if clave and existe(clave) else APK_UNIVERSAL


@router.get("/download/android", tags=["Downloads"])
async def download_android(abi: Optional[str] = None):
    """
    Redirect to a presigned S3 URL for the Android APK download.
    The presigned URL is cached in Redis for 50 minutes to avoid regenerating
    it on every request. `abi` (arm64-v8a, armeabi-v7a) pide el APK de esa arquitectura.
    """
    url = generate_presigned_url(clave_apk(abi, _s3_object_exists))
    if not url:
        raise HTTPException(status_code=404, detail="APK no disponible")
    return RedirectResponse(url=url, status_code=302)
