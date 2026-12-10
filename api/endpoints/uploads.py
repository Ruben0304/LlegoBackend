"""REST endpoints for image uploads.
These endpoints only upload images and return the path + presigned URL.
The actual data persistence happens via GraphQL mutations.
"""

import asyncio
from io import BytesIO

from bson import ObjectId
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status

from services.image_processing import (
    process_image_for_store_async,
    process_product_image_async,
)
from utils.auth import (
    get_current_user_id_from_header,
    require_admin_user_from_header,
)
from utils.rate_limit import RATE_LIMIT_UPLOADS, limiter
from utils.s3 import (
    AVATAR_IMAGE_VARIANT_KEYS,
    COVER_IMAGE_VARIANT_KEYS,
    generate_presigned_url,
    upload_file,
)

router = APIRouter(prefix="/upload", tags=["Uploads"])

# =============================================================================
# Security Configuration
# =============================================================================

from api.endpoints.upload_validation import (  # noqa: F401  (se reexportan)
    ALLOWED_3D_TYPES,
    ALLOWED_IMAGE_TYPES,
    ALLOWED_VIDEO_TYPES,
    IMAGE_SIGNATURES,
    MAX_FILE_SIZES,
    MODEL_3D_SIGNATURES,
    VIDEO_SIGNATURES,
    validate_3d_model_signature,
    validate_3d_upload,
    validate_image_signature,
    validate_upload,
    validate_video_signature,
    validate_video_upload,
)



# =============================================================================
# Upload Endpoints
# =============================================================================


@router.post("/business/avatar", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_business_avatar(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload avatar image for a business.
    Max size: 10MB | Output: 400x400 JPG + low/high variants
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    file_content = await validate_upload(image, "avatar", MAX_FILE_SIZES["avatar"])

    try:
        processed_content, extension = await process_image_for_store_async(
            file_content, "business_avatar", convert_to_jpg=True
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content,
            "businesses/avatars",
            entity_id,
            extension,
            thumbnail_variants=AVATAR_IMAGE_VARIANT_KEYS,
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"image_path": image_path, "image_url": generate_presigned_url(image_path)}


@router.post("/branch/avatar", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_branch_avatar(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload avatar image for a branch.
    Max size: 10MB | Output: 400x400 JPG + low/high variants
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    file_content = await validate_upload(image, "avatar", MAX_FILE_SIZES["avatar"])

    try:
        processed_content, extension = await process_image_for_store_async(
            file_content, "branch_avatar", convert_to_jpg=True
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content,
            "branches/avatars",
            entity_id,
            extension,
            thumbnail_variants=AVATAR_IMAGE_VARIANT_KEYS,
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"image_path": image_path, "image_url": generate_presigned_url(image_path)}


@router.post("/branch/cover", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_branch_cover(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload cover image for a branch.
    Max size: 10MB | Output: 1920x1080 JPG (16:9) + low/high variants
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    file_content = await validate_upload(image, "cover", MAX_FILE_SIZES["cover"])

    try:
        processed_content, extension = await process_image_for_store_async(
            file_content, "branch_cover", convert_to_jpg=True
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content,
            "branches/covers",
            entity_id,
            extension,
            thumbnail_variants=COVER_IMAGE_VARIANT_KEYS,
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"image_path": image_path, "image_url": generate_presigned_url(image_path)}


@router.post("/product/image", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_product_image(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload image for a product.
    Max size: 10MB | Preserves transparency (PNG/WebP supported)
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    file_content = await validate_upload(image, "product", MAX_FILE_SIZES["product"])

    filename = image.filename or "image.png"
    original_ext = "." + filename.split(".")[-1].lower() if "." in filename else ".png"

    # Sanitize extension
    if original_ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        original_ext = ".png"

    try:
        processed_content, extension = await process_product_image_async(
            file_content, original_ext
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content,
            "products",
            entity_id,
            extension,
            thumbnail_variants=("muy_baja", "baja", "media", "alta"),
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"image_path": image_path, "image_url": generate_presigned_url(image_path)}


@router.post("/showcase/image", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_showcase_image(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload image for a showcase.
    Max size: 10MB | Preserves transparency (PNG/WebP supported)
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    file_content = await validate_upload(image, "showcase", MAX_FILE_SIZES["product"])

    filename = image.filename or "image.png"
    original_ext = "." + filename.split(".")[-1].lower() if "." in filename else ".png"

    # Sanitize extension
    if original_ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        original_ext = ".png"

    try:
        processed_content, extension = await process_product_image_async(
            file_content, original_ext
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content, "showcases", entity_id, extension
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"image_path": image_path, "image_url": generate_presigned_url(image_path)}


MENU_IMAGE_MAX_SIDE = 2560
MENU_IMAGE_JPEG_QUALITY = 90


def _prepare_menu_image(content: bytes) -> bytes:
    """Normalize a menu photo for OCR: fix EXIF rotation, RGB JPEG, long side <= 2560px.

    Menus are NOT resized like product photos (1440x1800): dense menus lose text
    when downscaled, and that text is what the OCR search indexes.
    """
    from PIL import Image, ImageOps

    with Image.open(BytesIO(content)) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((MENU_IMAGE_MAX_SIDE, MENU_IMAGE_MAX_SIDE))
        out = BytesIO()
        img.save(out, format="JPEG", quality=MENU_IMAGE_JPEG_QUALITY, optimize=True)
        return out.getvalue()


@router.post("/branch-menu/image", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_branch_menu_image(
    request: Request,
    branch_id: str = Form(...),
    image: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload the menu (carta) photo of a branch. Returns the S3 key to pass to the
    `setBranchMenu` mutation, which checks branch access and queues the OCR.
    Max size: 10MB | Kept at high resolution so the OCR can read small print.
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    from services.access.access_checker import access_checker

    if not ObjectId.is_valid(branch_id):
        raise HTTPException(status_code=400, detail="Sucursal inválida")
    branch_id = str(ObjectId(branch_id))
    has_access, error = await access_checker.check_branch_access(user_id, branch_id)
    if not has_access:
        raise HTTPException(status_code=403, detail=error)

    file_content = await validate_upload(image, "carta", MAX_FILE_SIZES["product"])

    try:
        processed_content = await asyncio.to_thread(_prepare_menu_image, file_content)
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content,
            f"branch_menus/{branch_id}",
            entity_id,
            ".jpg",
            generate_thumbnails=False,
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"image_path": image_path, "image_url": generate_presigned_url(image_path)}


@router.post("/user/avatar", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_user_avatar(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload avatar image for a user.
    Max size: 2MB | Output: 400x400 JPG
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    file_content = await validate_upload(image, "avatar", MAX_FILE_SIZES["avatar"])

    try:
        processed_content, extension = await process_image_for_store_async(
            file_content, "user_avatar", convert_to_jpg=True
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = user_id

    try:
        image_path = await upload_file(
            processed_content, "users/avatars", entity_id, extension
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"image_path": image_path, "image_url": generate_presigned_url(image_path)}


@router.post("/payment/proof", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_payment_proof(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload proof/receipt image for manual transfer confirmation.
    Max size: 10MB | Preserves transparency (PNG/WebP supported)
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    file_content = await validate_upload(
        image, "payment_proof", MAX_FILE_SIZES["payment_proof"]
    )

    filename = image.filename or "proof.png"
    original_ext = "." + filename.split(".")[-1].lower() if "." in filename else ".png"
    if original_ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        original_ext = ".png"

    try:
        processed_content, extension = await process_product_image_async(
            file_content, original_ext
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content, "payments/proofs", entity_id, extension
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"proof_path": image_path, "proof_url": generate_presigned_url(image_path)}


@router.post("/kyc/evidence", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_kyc_evidence(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Foto del documento o selfie para la verificación KYC del pago en efectivo.

    Antes las apps usaban /upload/user/avatar, que deja la imagen en 400x400 (el documento
    no se leía). Aquí se procesa como una foto de producto (hasta 1440x1800) y se guarda en
    kyc/evidence/<usuario>_..., la única carpeta que el KYC acepta además de la antigua.
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    file_content = await validate_upload(
        image, "kyc_evidence", MAX_FILE_SIZES["kyc_evidence"]
    )

    filename = image.filename or "evidence.jpg"
    original_ext = "." + filename.split(".")[-1].lower() if "." in filename else ".jpg"
    if original_ext not in (".jpg", ".jpeg", ".png", ".webp"):
        original_ext = ".jpg"

    try:
        processed_content, extension = await process_product_image_async(
            file_content, original_ext
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    try:
        image_path = await upload_file(
            processed_content, "kyc/evidence", user_id, extension
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"image_path": image_path}


@router.post("/business-type/model3d", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_business_type_model3d(
    request: Request,
    model: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload 3D model for a business type configuration.
    Max size: 50MB | Allowed formats: .usdz, .glb

    This endpoint uploads the 3D model to S3 and returns the path and presigned URL.
    Use the returned model_path in the createBusinessTypeConfig or updateBusinessTypeConfig mutation.

    Note: Only admins should use this endpoint (validated in the GraphQL mutation).
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    # Validate and read the 3D model file
    file_content, extension = await validate_3d_upload(model, MAX_FILE_SIZES["model3d"])

    # Generate unique ID for the model
    entity_id = str(ObjectId())

    try:
        model_path = await upload_file(
            file_content, "business-types/models", entity_id, extension
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail="Error subiendo modelo 3D")

    return {"model_path": model_path, "model_url": generate_presigned_url(model_path)}


@router.post("/tutorial/video", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_tutorial_video(
    request: Request,
    video: UploadFile = File(...),
    user_id: str = Depends(require_admin_user_from_header),
):
    """
    Upload video for a tutorial.
    Max size: 100MB | Allowed formats: .mp4, .mov, .avi, .webm

    This endpoint uploads the video to S3 and returns the path and presigned URL.
    Use the returned video_path in the createTutorial or updateTutorial mutation.

    Solo admins: la dependencia exige JWT con rol admin (401/403), igual que
    las mutations de tutoriales.
    """
    # Validate and read the video file
    file_content, extension = await validate_video_upload(
        video, MAX_FILE_SIZES["video"]
    )

    # Generate unique ID for the video
    entity_id = str(ObjectId())

    try:
        video_path = await upload_file(
            file_content, "tutorials/videos", entity_id, extension
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail="Error subiendo video")

    return {"video_path": video_path, "video_url": generate_presigned_url(video_path)}


@router.post("/tutorial/thumbnail", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_tutorial_thumbnail(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(require_admin_user_from_header),
):
    """
    Upload thumbnail image for a tutorial.
    Max size: 5MB | Output: Optimized image

    This endpoint uploads the thumbnail to S3 and returns the path and presigned URL.
    Use the returned thumbnail_path in the createTutorial or updateTutorial mutation.

    Solo admins: la dependencia exige JWT con rol admin (401/403), igual que
    las mutations de tutoriales.
    """
    file_content = await validate_upload(
        image, "thumbnail", MAX_FILE_SIZES["thumbnail"]
    )

    try:
        processed_content, extension = await process_image_for_store_async(
            file_content, "tutorial_thumbnail", convert_to_jpg=True
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content, "tutorials/thumbnails", entity_id, extension
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo thumbnail")

    return {
        "thumbnail_path": image_path,
        "thumbnail_url": generate_presigned_url(image_path),
    }


@router.post("/promotion/video", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_promotion_video(
    request: Request,
    video: UploadFile = File(...),
    user_id: str = Depends(require_admin_user_from_header),
):
    """
    Upload video for a promotional video (stories-style player).
    Max size: 100MB | Allowed formats: .mp4, .mov, .avi, .webm

    Uploads the video to S3 and returns the path and presigned URL.
    Use the returned video_path in the createPromotionalVideo or
    updatePromotionalVideo mutation.

    Solo admins: la dependencia exige JWT con rol admin (401/403), igual que
    las mutations de vídeos promocionales.
    """
    file_content, extension = await validate_video_upload(
        video, MAX_FILE_SIZES["video"]
    )

    entity_id = str(ObjectId())

    try:
        video_path = await upload_file(
            file_content, "promotions/videos", entity_id, extension
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo video")

    return {"video_path": video_path, "video_url": generate_presigned_url(video_path)}


@router.post("/ad-campaign/creative", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_ad_campaign_creative(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload the exported ad-campaign creative photo (the Canva-style card the
    business designed and flattened to a single image in LlegoBusiness).
    Max size: 10MB | Preserves transparency (PNG/WebP supported).

    Returns the S3 path; set it on CreateAdCampaignInput.creativeImagePath in
    the createAdCampaign mutation.
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    file_content = await validate_upload(image, "ad_creative", MAX_FILE_SIZES["product"])

    filename = image.filename or "image.png"
    original_ext = "." + filename.split(".")[-1].lower() if "." in filename else ".png"
    if original_ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        original_ext = ".png"

    try:
        processed_content, extension = await process_product_image_async(
            file_content, original_ext
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content,
            "ad_campaigns",
            entity_id,
            extension,
            thumbnail_variants=("baja", "media"),
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"image_path": image_path, "image_url": generate_presigned_url(image_path)}


@router.post("/promo/image", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_promo_image(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload the photo for a promo submitted from the customer app by a business
    that is not registered in Llego.
    Max size: 10MB | Allowed formats: .jpg, .jpeg, .png, .webp, .gif

    Returns the S3 path; pass it as imagePath to the createPromoRequest mutation.
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    file_content = await validate_upload(image, "promo_image", MAX_FILE_SIZES["product"])

    filename = image.filename or "image.png"
    original_ext = "." + filename.split(".")[-1].lower() if "." in filename else ".png"
    if original_ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        original_ext = ".png"

    try:
        processed_content, extension = await process_product_image_async(
            file_content, original_ext
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content,
            "promos/images",
            entity_id,
            extension,
            thumbnail_variants=("baja", "media"),
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"image_path": image_path, "image_url": generate_presigned_url(image_path)}


@router.post("/promo/video", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_promo_video(
    request: Request,
    video: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id_from_header),
):
    """
    Upload the video for a promo submitted from the customer app by a business
    that is not registered in Llego.
    Max size: 100MB | Allowed formats: .mp4, .mov, .avi, .webm

    Returns the S3 path; pass it as videoPath to the createPromoRequest mutation.
    """
    if not user_id:
        raise HTTPException(status_code=401, detail="No autorizado")

    file_content, extension = await validate_video_upload(
        video, MAX_FILE_SIZES["video"]
    )

    entity_id = str(ObjectId())

    try:
        video_path = await upload_file(
            file_content, "promos/videos", entity_id, extension
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo video")

    return {"video_path": video_path, "video_url": generate_presigned_url(video_path)}


@router.post("/promotion/thumbnail", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_promotion_thumbnail(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(require_admin_user_from_header),
):
    """
    Upload thumbnail image for a promotional video.
    Max size: 5MB | Output: Optimized image

    Uploads the thumbnail to S3 and returns the path and presigned URL.
    Use the returned thumbnail_path in the createPromotionalVideo or
    updatePromotionalVideo mutation.

    Solo admins: la dependencia exige JWT con rol admin (401/403), igual que
    las mutations de vídeos promocionales.
    """
    file_content = await validate_upload(
        image, "thumbnail", MAX_FILE_SIZES["thumbnail"]
    )

    try:
        processed_content, extension = await process_image_for_store_async(
            file_content, "promotion_thumbnail", convert_to_jpg=True
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content, "promotions/thumbnails", entity_id, extension
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo thumbnail")

    return {
        "thumbnail_path": image_path,
        "thumbnail_url": generate_presigned_url(image_path),
    }


@router.post("/platform-banner/image", status_code=status.HTTP_200_OK)
@limiter.limit(RATE_LIMIT_UPLOADS)
async def upload_platform_banner_image(
    request: Request,
    image: UploadFile = File(...),
    user_id: str = Depends(require_admin_user_from_header),
):
    """
    Sube la imagen de un banner del carrusel del feed (`platformBanners`).
    Máx. 10MB | Se recorta/redimensiona a 1920x1080 (16:9), como las portadas.

    Devuelve el path de S3: pásalo como imagePath a createPlatformBanner o
    updatePlatformBanner. Solo admins (401 sin token, 403 con otro rol), igual
    que las mutations de banners.
    """
    file_content = await validate_upload(image, "cover", MAX_FILE_SIZES["cover"])

    try:
        processed_content, extension = await process_image_for_store_async(
            file_content, "branch_cover", convert_to_jpg=True
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Error procesando imagen")

    entity_id = str(ObjectId())

    try:
        image_path = await upload_file(
            processed_content, "platform_banners", entity_id, extension
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Error subiendo imagen")

    return {"image_path": image_path, "image_url": generate_presigned_url(image_path)}
