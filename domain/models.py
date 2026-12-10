"""Pydantic models for data validation and serialization."""

from datetime import datetime
from typing import Any, Dict, List, Optional, Union

from bson import ObjectId
from pydantic import BaseModel, Field

from .py_object_id import PyObjectId

# =============================================================================
# Transfer/Payment Models (shared by Platform and Branch)
# =============================================================================


class TransferAccount(BaseModel):
    """A bank card account for receiving CUP transfers."""

    cardNumber: str
    confirmPhone: Optional[str] = None  # normalized as 8 digits
    cardHolderName: Optional[str] = None
    isActive: bool = True


class QrPayment(BaseModel):
    """A QR code value for online payments (EnZona, etc.)."""

    value: str
    isActive: bool = True


class TransferPhone(BaseModel):
    """A phone number for mobile transfers (TransfermÃ³vil, etc.)."""

    phone: str
    isActive: bool = True


class SavedAddress(BaseModel):
    """A saved delivery address stored in the user's profile."""

    id: str  # UUID generated at creation
    label: str  # Alias visible (ej: "Casa", "Trabajo")
    street: str
    city: Optional[str] = None
    reference: Optional[str] = None
    addressType: str = "house"  # "house" | "apartment" | "office" | "other"
    buildingName: Optional[str] = None
    floor: Optional[str] = None
    apartment: Optional[str] = None
    deliveryInstructions: Optional[str] = None
    latitude: float
    longitude: float


class User(BaseModel):
    id: PyObjectId = Field(alias="_id")
    name: str
    email: str
    username: str  # Unique username, defaults to email prefix
    phone: Optional[str] = None
    password: Optional[str] = None
    role: str = "customer"  # "merchant" or "customer"
    avatar: Optional[str] = None
    businessIds: List[PyObjectId] = []
    branchIds: List[PyObjectId] = []
    businessAccessIds: List[
        PyObjectId
    ] = []  # IDs de BusinessAccess activos (acceso a negocios completos)
    wallet: Dict[str, float] = Field(
        default_factory=lambda: {"local": 0.00, "usd": 0.00}
    )
    walletStatus: str = "active"  # "active", "frozen", "closed"
    createdAt: datetime
    authProvider: str = "local"
    providerUserId: Optional[str] = None
    applePrivateEmail: Optional[str] = None
    location: Optional[Dict[str, Any]] = (
        None  # GeoJSON: {"type": "Point", "coordinates": [lon, lat]}
    )
    isPro: bool = False
    aiConsultasLimit: Optional[Dict[str, Any]] = None
    # Saved delivery addresses (Uber Eats / Glovo style)
    savedAddresses: List["SavedAddress"] = []
    defaultAddressId: Optional[str] = None  # ID of the default address
    # Denormalized counter of successfully delivered orders
    deliveredOrdersCount: int = 0
    # Account deletion scheduled at (Apple Guideline 5.1.1(v) — 30-day grace period)
    scheduledDeletionAt: Optional[datetime] = None
    # Last authenticated GraphQL request, written throttled by LastSeenExtension
    # (schema/extensions.py). The only activity signal the backend has — login
    # writes nothing and JWTs are stateless. ⚠️ Any new field here must also be
    # declared on UserType (schema/users/types.py), which is built with
    # UserType(**to_strawberry_dict(user)) — see the warning above Business.
    lastSeenAt: Optional[datetime] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


# ⚠️ Business/Branch/Product se convierten a sus tipos GraphQL (BusinessType,
# BranchType, ProductType, ScoredProductType, ScoredBranchType, NearbyBranchType...)
# desvolcando el modelo COMPLETO con to_strawberry_dict()/model_dump() vía
# `SomeType(**data)`. Si agregas un campo nuevo aquí y ese campo NO está
# declarado en el/los tipo(s) GraphQL correspondientes, esas queries revientan
# con "unexpected keyword argument" en tiempo de request (no lo detecta
# py_compile ni ningún chequeo de sintaxis).
#
# Antes de agregar un campo a estos 3 modelos:
# 1. `grep -rn "BusinessType(\|BranchType(\|ProductType("` en schema/ para ver
#    TODOS los sitios de construcción.
# 2. Para Branch: usa el exclude set de `branch_to_dict()` en
#    schema/branches/utils.py (ya cubre BranchType/ScoredBranchType/
#    NearbyBranchType en un solo lugar) si el campo no debe exponerse.
# 3. Para Business/Product: no hay helper centralizado — o agregas el campo
#    también a BusinessType/ProductType/ScoredProductType (mismo patrón que
#    createdAt), o excluyes explícitamente en cada `to_strawberry_dict(...)`
#    que lo consuma.
class Business(BaseModel):
    id: PyObjectId = Field(alias="_id")
    name: str
    ownerId: PyObjectId
    globalRating: float
    avatar: str
    description: Optional[str] = None
    tags: Optional[List[str]] = None
    isActive: bool = True
    approvalStatus: str = "pending"  # "pending", "approved", "rejected"
    rejectionReason: Optional[str] = None
    approvedAt: Optional[datetime] = None
    rejectedAt: Optional[datetime] = None
    createdAt: datetime
    updatedAt: Optional[datetime] = None
    # Business-set default delivery fee. Purely informational — it's shown to
    # the business alongside a data-driven suggestion, but it never feeds
    # into the real per-order fee, which is still calculate_delivery_fee_h3
    # (services/orders/utils.py) based on delivery zones.
    predefinedDeliveryFee: Optional[float] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class Coordinates(BaseModel):
    type: str = "Point"
    coordinates: List[float]  # [longitude, latitude]


# =============================================================================
# Branch Schedule Models
# =============================================================================


class TimeRange(BaseModel):
    """A single open/close time range in HH:MM 24h format."""

    open: str
    close: str


class DaySchedule(BaseModel):
    """Schedule for a single day of the week."""

    day: int  # 0=Dom, 1=Lun, 2=Mar, 3=Mie, 4=Jue, 5=Vie, 6=Sab
    isOpen: bool = True
    hours: List[TimeRange] = []


class TemporaryStatus(BaseModel):
    """Temporary override for branch open/closed status.

    Si `date` está presente (YYYY-MM-DD), el override aplica solo ese día. Si la
    fecha no coincide con el día actual, los consumidores deben ignorar el override
    y usar el horario semanal regular.
    """

    temporallyClosed: bool = False  # Closed despite being within open hours
    temporallyOpen: bool = False    # Solo cuenta con openTime/closeTime; sin horas = horario semanal
    reason: Optional[str] = None
    date: Optional[str] = None       # YYYY-MM-DD; el override aplica solo ese día
    openTime: Optional[str] = None   # "HH:MM" 24h, horario especial de ese día
    closeTime: Optional[str] = None  # "HH:MM" 24h, horario especial de ese día


class BranchSchedule(BaseModel):
    """Full weekly schedule for a branch, with optional temporary status override."""

    days: List[DaySchedule]
    temporaryStatus: Optional[TemporaryStatus] = None


class Branch(BaseModel):
    id: PyObjectId = Field(alias="_id")
    businessId: PyObjectId
    name: str
    address: Optional[str] = None
    coordinates: Coordinates
    phone: str
    schedule: BranchSchedule
    managerIds: List[PyObjectId]
    isActive: bool = True
    status: Optional[str] = None
    avatar: Optional[str] = None
    coverImage: Optional[str] = None
    socialMedia: Optional[Dict[str, str]] = None
    tipos: List[str] = []  # ["restaurante", "dulceria", "tienda", "perfumeria"]
    paymentMethodIds: List[
        Union[PyObjectId, str]
    ] = []  # IDs de mÃ©todos de pago aceptados
    wallet: Dict[str, float] = Field(
        default_factory=lambda: {"local": 0.00, "usd": 0.00}
    )
    walletStatus: str = "active"  # "active", "frozen", "closed"
    useAppMessaging: bool = (
        True  # True = mensajeria por la app, False = mensajeria por cuenta propia
    )
    catalogOnly: bool = False  # True = solo catálogo, sin pedidos ni mensajería
    acceptingOrders: bool = True  # False = pausa temporal de pedidos (cocina saturada, etc.)
    pickupEnabled: bool = False  # Click & collect enabled for this branch
    vehicles: List[str] = []  # ["moto", "bicicleta", "carro", "camion", "a_pie"]
    deliveryRadius: Optional[float] = None  # Radio de entrega en km
    # Currency acceptance: "CUP", "USD", or "BOTH"
    acceptedCurrency: Optional[str] = None
    # Exchange rate (only used when acceptedCurrency is "BOTH")
    exchangeRate: Optional[int] = None  # Tasa de cambio USD a CUP
    # Transfer payment info
    accounts: List[TransferAccount] = []
    qrPayments: List[QrPayment] = []
    phones: List[TransferPhone] = []

    # QvaPay / Zelle (TronDealer) acceptance
    acceptsQvapay: bool = False
    acceptsZelle: bool = False  # enables TronDealer (USDT/Zelle) payments
    qvapayUsername: Optional[str] = None  # QvaPay username for manual resend
    zelleEmail: Optional[str] = None  # Zelle email shown to customer
    cashKycEnabled: bool = False
    cashKycPolicyVersion: str = "cash-kyc-v1"
    cashKycMinConfidence: float = 0.85
    cashKycTtlDays: int = 30
    forceReverify: bool = False

    code: Optional[str] = None  # Auto-generated short code, e.g. "mir", "fou.par"

    # Demo mode: marks this branch as the App Store review demo store
    isDemoStore: bool = False

    # Price positioning within its niche (recomputed by a nightly job).
    # priceTier: "economica" | "promedio" | "cara" (None = not enough data yet).
    # priceIndex: ~1.0 = market price; >1 pricier, <1 cheaper than similar products.
    priceTier: Optional[str] = None
    priceIndex: Optional[float] = None
    priceConfidence: Optional[int] = None  # how many products backed the verdict
    pricePositioningUpdatedAt: Optional[datetime] = None

    createdAt: datetime
    updatedAt: Optional[datetime] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class Subcategory(BaseModel):
    name: str
    imageUrl: str


class Category(BaseModel):
    id: PyObjectId = Field(alias="_id")
    name: str
    imageUrl: str
    subcategories: List[Subcategory]
    createdAt: datetime

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class ProductCategory(BaseModel):
    """Product category model for organizing products by branch type."""

    id: PyObjectId = Field(alias="_id")
    branchType: str  # "restaurante", "dulceria", "tienda", "perfumeria"
    name: str
    iconIos: str  # iOS SF Symbol name
    iconWeb: str  # Material Design icon name for web
    iconAndroid: str  # Material Design icon name for Android
    createdAt: datetime

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class Product(BaseModel):
    id: PyObjectId = Field(alias="_id")
    branchId: PyObjectId
    name: str
    description: str
    weight: str
    price: float
    currency: str = "USD"
    image: str
    availability: bool = True
    categoryId: Optional[PyObjectId] = None
    variantListIds: List[PyObjectId] = []  # Referencias a listas globales de variantes
    createdAt: datetime
    updatedAt: Optional[datetime] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class ShowcaseItem(BaseModel):
    """Ãtem opcional detectado/manual dentro de una vitrina."""

    id: str
    name: str
    description: Optional[str] = None
    price: Optional[float] = None
    availability: bool = True


class Showcase(BaseModel):
    """Vitrina de una sucursal con foto principal y lista opcional de Ã­tems."""

    id: PyObjectId = Field(alias="_id")
    branchId: PyObjectId
    title: str
    image: str
    description: Optional[str] = None
    items: Optional[List[ShowcaseItem]] = None
    isActive: bool = True
    createdAt: datetime
    updatedAt: datetime

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class SmsOcr(BaseModel):
    """Modelo para datos extraÃ­dos de capturas de SMS bancarios mediante OCR."""

    id: PyObjectId = Field(alias="_id")
    quien_envio: str  # Remitente del mensaje
    banco: str  # Nombre del banco
    fecha: datetime  # Fecha de la transferencia
    es_mensaje_banco: bool  # ValidaciÃ³n de que es un mensaje bancario
    cantidad_transferida: float  # Monto de la transferencia
    numero_transferencia: str  # NÃºmero de referencia de la transferencia
    primeros_4_tarjeta: str  # Primeros 4 dÃ­gitos de la tarjeta
    ultimos_4_tarjeta: str  # Ãšltimos 4 dÃ­gitos de la tarjeta
    createdAt: datetime

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class PaymentMethod(BaseModel):
    """
    Payment method model.

    Defines available payment methods with their commission rates,
    refund policies, and configuration.
    """

    id: Union[PyObjectId, str] = Field(alias="_id")

    # Basic info
    name: str  # "Wallet USD", "TransfermÃ³vil", "Stripe", "Efectivo"
    code: str  # "wallet_usd", "wallet_cup", "transfermovil", "stripe", "cash"
    currency: str  # "CUP", "USD"
    method: str  # "wallet", "transfer", "stripe", "cash"

    # Commission configuration
    commissionPercent: float = 0.0  # e.g., 2.5 = 2.5% charged to customer
    deliveryFeePercent: float = 0.0  # Extra % for cash payments covering delivery

    # Refund and confirmation settings
    isRefundable: bool = True
    requiresProof: bool = False  # True for bank transfers
    requiresBusinessConfirmation: bool = False  # True for manual methods
    expirationMinutes: Optional[int] = (
        None  # Time limit to complete payment (null = no limit)
    )

    # Display configuration
    isActive: bool = True
    displayOrder: int = 0  # Order in UI
    iconUrl: Optional[str] = None
    instructions: Optional[str] = None  # "Transferir a cuenta X..."

    # Timestamps
    createdAt: datetime = Field(default_factory=datetime.utcnow)
    updatedAt: datetime = Field(default_factory=datetime.utcnow)

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class WalletTransaction(BaseModel):
    """Transaction record for wallet operations."""

    id: PyObjectId = Field(alias="_id")
    fromOwnerId: Optional[PyObjectId] = None  # None for external deposits
    fromOwnerType: Optional[str] = None  # "user" or "branch"
    toOwnerId: Optional[PyObjectId] = None  # None for withdrawals
    toOwnerType: Optional[str] = None  # "user" or "branch"
    amount: float
    currency: str  # "local" or "usd"
    type: str  # "transfer", "deposit", "withdrawal"
    status: str = "completed"  # "pending", "completed", "failed", "reversed"
    description: Optional[str] = None
    metadata: Optional[dict] = (
        None  # Additional info (order_id, payment_gateway_id, etc)
    )
    createdAt: datetime
    completedAt: Optional[datetime] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class WalletBalance(BaseModel):
    """Wallet balance response model."""

    local: float = 0.00
    usd: float = 0.00


class StripePaymentLink(BaseModel):
    """Stripe Payment Link model for tracking recharge links."""

    id: PyObjectId = Field(alias="_id")
    userId: PyObjectId
    url: str
    productId: str
    priceId: str
    currency: str
    isActive: bool = True
    totalReceived: float = 0.0
    usageCount: int = 0
    createdAt: datetime
    lastUsedAt: Optional[datetime] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class BranchInvitation(BaseModel):
    """
    CÃ³digo de invitaciÃ³n para administrar sucursales o negocios completos.
    Permite a dueÃ±os de negocios invitar usuarios con acceso temporal o indefinido.
    """

    id: PyObjectId = Field(alias="_id")
    code: str  # CÃ³digo Ãºnico, ej. "INV-A7B3C2-D9E4F1"

    # Tipo de invitaciÃ³n
    invitationType: (
        str  # "branch" (sucursal especÃ­fica) o "business" (negocio completo)
    )
    branchId: Optional[PyObjectId] = None  # EspecÃ­fico para tipo "branch"
    businessId: PyObjectId  # Siempre presente

    # Control de acceso temporal
    accessDurationDays: Optional[int] = None  # None = indefinido, int = dÃ­as de acceso

    # Metadatos
    createdBy: PyObjectId  # ID del usuario dueÃ±o del negocio
    createdAt: datetime

    # Estado del cÃ³digo
    status: str = "pending"  # "pending", "used", "revoked"
    usedBy: Optional[PyObjectId] = None  # ID del usuario que canjeÃ³ el cÃ³digo
    usedAt: Optional[datetime] = None

    # ExpiraciÃ³n del acceso (calculado al momento del canje)
    accessExpiresAt: Optional[datetime] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class BusinessAccess(BaseModel):
    """
    Registro de acceso de usuario a nivel de negocio completo.
    Permite acceso automÃ¡tico a todas las sucursales (presentes y futuras).
    """

    id: PyObjectId = Field(alias="_id")
    userId: PyObjectId
    businessId: PyObjectId
    invitationId: PyObjectId  # Referencia al cÃ³digo que otorgÃ³ el acceso

    # Control temporal
    grantedAt: datetime
    expiresAt: Optional[datetime] = None  # None = indefinido

    # Estado
    isActive: bool = True
    revokedAt: Optional[datetime] = None
    revokedBy: Optional[PyObjectId] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class AndroidConfig(BaseModel):
    """Android app version configuration."""

    minVersion: str  # Minimum version allowed
    currentVersion: str  # Latest available version
    updateUrl: str  # URL to download the update
    storeUrl: str  # Google Play Store URL
    appSize: str  # App size (e.g., "25 MB")
    apkSha256: Optional[str] = None  # SHA-256 del APK en hex minúsculas; None = sin checksum


class IosConfig(BaseModel):
    """iOS app version configuration."""

    minVersion: str  # Minimum version allowed
    currentVersion: str  # Latest available version
    storeUrl: str  # App Store URL


class MaintenanceConfig(BaseModel):
    """Maintenance mode configuration."""

    enabled: bool  # Whether maintenance mode is active
    message: Optional[str] = None  # Message to display during maintenance


class AppConfig(BaseModel):
    """
    App version and configuration management for customer app.
    Controls minimum versions, update URLs, maintenance mode, etc.
    """

    id: PyObjectId = Field(alias="_id")
    android: AndroidConfig
    ios: IosConfig
    maintenance: MaintenanceConfig
    updateMessage: Optional[str] = None  # Message to show when update is available
    changelog: Optional[str] = None  # Release notes
    releaseDate: datetime  # Date of the latest release

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class BusinessAppConfig(BaseModel):
    """
    App version and configuration management for business/merchant app.
    Controls minimum versions, update URLs, maintenance mode, etc.
    """

    id: PyObjectId = Field(alias="_id")
    android: AndroidConfig
    ios: IosConfig
    maintenance: MaintenanceConfig
    updateMessage: Optional[str] = None  # Message to show when update is available
    changelog: Optional[str] = None  # Release notes
    releaseDate: datetime  # Date of the latest release

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class CourierAppConfig(BusinessAppConfig):
    """
    Versiones y mantenimiento de la app de choferes (AppMensajeros), colección
    `courier_app_config`. Misma forma que la de negocios; la consulta
    `courierAppConfig` al arrancar para bloquear versiones viejas.
    """


class FeedbackType(str):
    """Enum for feedback types."""

    BUG = "BUG"
    FEATURE_REQUEST = "FEATURE_REQUEST"
    IMPROVEMENT = "IMPROVEMENT"


class FeedbackStatus(str):
    """Enum for feedback status."""

    PENDING = "PENDING"
    IN_REVIEW = "IN_REVIEW"
    RESOLVED = "RESOLVED"
    DISMISSED = "DISMISSED"


class Feedback(BaseModel):
    """
    User feedback model for bug reports, feature requests, and improvements.
    Allows users to provide feedback and ratings about the app.
    """

    id: PyObjectId = Field(alias="_id")
    userId: PyObjectId  # Reference to User
    type: str  # FeedbackType enum value
    description: str
    rating: int = Field(ge=1, le=5)  # 1-5 stars validation
    status: str = "PENDING"  # FeedbackStatus enum value
    createdAt: datetime = Field(default_factory=datetime.utcnow)
    updatedAt: Optional[datetime] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class QuestionType(str):
    """Enum for survey question types."""

    MULTIPLE_CHOICE = "MULTIPLE_CHOICE"
    TEXT = "TEXT"


class SurveyQuestion(BaseModel):
    """Embedded survey question model."""

    questionId: str  # Unique ID for this question
    text: str  # Question text
    type: str  # QuestionType enum value
    options: Optional[List[str]] = None  # Only for MULTIPLE_CHOICE
    required: bool = True


class Survey(BaseModel):
    """
    Survey model with embedded questions.
    Allows admins to create surveys for user feedback.
    """

    id: PyObjectId = Field(alias="_id")
    title: str
    description: Optional[str] = None
    questions: List[SurveyQuestion]  # Embedded questions
    isActive: bool = True
    createdAt: datetime = Field(default_factory=datetime.utcnow)
    updatedAt: Optional[datetime] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class QuestionResponse(BaseModel):
    """Embedded question response model."""

    questionId: str
    answer: str  # Selected option or free text


class SurveyResponse(BaseModel):
    """
    User response to a survey.
    Stores answers to all questions in a survey.
    """

    id: PyObjectId = Field(alias="_id")
    surveyId: PyObjectId  # Reference to Survey
    userId: PyObjectId  # Reference to User
    responses: List[QuestionResponse]  # Embedded responses
    createdAt: datetime = Field(default_factory=datetime.utcnow)

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class FavoriteCart(BaseModel):
    """
    User favorites and cart items.
    Stores product favorites and cart items for users.
    """

    id: PyObjectId = Field(alias="_id")
    userId: PyObjectId  # Reference to User
    productId: PyObjectId  # Reference to Product
    type: str  # "favorite" or "cart"
    createdAt: datetime = Field(default_factory=datetime.utcnow)

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class ClickedItem(BaseModel):
    """Embedded clicked item in search."""

    itemId: str  # Product or Business ID
    itemType: str  # "product" or "business"
    clicks: List[datetime]  # Array of click timestamps


class Search(BaseModel):
    """
    User search history with clicked items tracking.
    Stores search queries and tracks which items were clicked.
    """

    id: PyObjectId = Field(alias="_id")
    userId: PyObjectId  # Reference to User
    query: str  # Search query text
    clickedItems: List[ClickedItem] = []  # Items clicked from this search
    createdAt: datetime = Field(default_factory=datetime.utcnow)

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class ChatMessage(BaseModel):
    """
    Chat message for AI assistant conversation memory.
    Stores user and AI messages for context in conversations.
    """

    id: PyObjectId = Field(alias="_id")
    sessionId: str  # user_id from JWT
    role: str  # "user" or "assistant"
    content: str  # Message text
    createdAt: datetime = Field(default_factory=datetime.utcnow)

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class DraftOrderItem(BaseModel):
    """Item in a draft order."""

    productId: str
    name: str
    price: float
    quantity: int
    imageUrl: str


class DraftOrder(BaseModel):
    """
    Draft order created by AI assistant.
    Pending user confirmation before creating real order.
    """

    id: PyObjectId = Field(alias="_id")
    sessionId: str  # user_id from JWT
    customerId: PyObjectId  # Same as sessionId
    branchId: PyObjectId
    businessId: PyObjectId
    branchAvatar: Optional[str] = None  # Denormalized branch avatar URL
    items: List[DraftOrderItem]
    subtotal: float
    deliveryFee: float
    total: float
    currency: str = "USD"
    deliveryAddress: Optional[Dict[str, Any]] = (
        None  # Will be structured as DeliveryAddress
    )
    paymentMethodId: Optional[Union[PyObjectId, str]] = None
    status: str = (
        "pending_confirmation"  # "pending_confirmation", "confirmed", "cancelled"
    )
    createdAt: datetime = Field(default_factory=datetime.utcnow)
    expiresAt: datetime  # Auto-expire after 1 hour

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class BranchLike(BaseModel):
    """
    User likes for branches.
    Stores branch likes for users (similar to FavoriteCart but for branches).
    """

    id: PyObjectId = Field(alias="_id")
    userId: PyObjectId  # Reference to User
    branchId: PyObjectId  # Reference to Branch
    createdAt: datetime = Field(default_factory=datetime.utcnow)

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class DeliveryZone(BaseModel):
    """Zona hexagonal H3 con configuraciÃ³n de precios de envÃ­o para delivery por la app."""

    id: PyObjectId = Field(alias="_id")
    h3Index: str  # H3 index at resolution 7, e.g. "872a1008fffffff"
    resolution: int = 7  # H3 resolution level
    name: Optional[str] = None  # "La Habana Centro", "Vedado", etc.

    # Pricing
    baseFee: float  # Tarifa base para entregar EN esta zona
    perKmFee: float = 50.0  # Costo adicional por km
    currency: str = "CUP"  # Moneda de los precios de envÃ­o
    surchargePercent: float = 0.0  # Recargo % (zona de alta demanda, etc.)

    # Rules
    isActive: bool = True
    minOrderAmount: Optional[float] = None  # Monto mÃ­nimo para pedir en esta zona
    maxDeliveryFee: Optional[float] = None  # Tope mÃ¡ximo del envÃ­o

    # Metadata
    city: Optional[str] = None
    province: Optional[str] = None
    createdAt: datetime = Field(default_factory=datetime.utcnow)
    updatedAt: datetime = Field(default_factory=datetime.utcnow)

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class Tutorial(BaseModel):
    """
    Tutorial model for app usage guides.
    Stores video tutorials with metadata for customer and merchant apps.
    """

    id: PyObjectId = Field(alias="_id")
    title: str  # Tutorial title
    description: str  # Tutorial description
    videoUrl: str  # S3 path to video (without signature)
    duration: int  # Video duration in seconds
    appTarget: str  # Target app: "customer", "merchant", "both"
    thumbnailUrl: Optional[str] = None  # S3 path to thumbnail image
    order: int = 0  # Display order (lower = first)
    isActive: bool = True  # Whether tutorial is active/published
    tags: List[str] = []  # Tags for categorization
    createdAt: datetime = Field(default_factory=datetime.utcnow)
    updatedAt: Optional[datetime] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class PromotionalVideo(BaseModel):
    """
    Promotional video shown in an Instagram-stories style player.
    Optionally attributed to a branch (sucursal) for profile metadata.
    """

    id: PyObjectId = Field(alias="_id")
    title: str  # Promo title
    description: str  # Promo description
    videoUrl: str  # S3 path to video (without signature)
    duration: int  # Video duration in seconds
    appTarget: str  # Target app: "customer", "merchant", "both"
    thumbnailUrl: Optional[str] = None  # S3 path to thumbnail image
    branchId: Optional[PyObjectId] = None  # Branch that uploaded the promo (optional)
    order: int = 0  # Display order (lower = first)
    isActive: bool = True  # Whether the promo is active/published
    tags: List[str] = []  # Tags for categorization
    createdAt: datetime = Field(default_factory=datetime.utcnow)
    updatedAt: Optional[datetime] = None

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class ComboModifier(BaseModel):
    """Modificador para un producto dentro del combo (ej: sin cebolla, extra queso)."""

    name: str
    priceAdjustment: float = 0.0  # Costo adicional/descuento


class ComboOption(BaseModel):
    """Producto seleccionable dentro de un slot del combo."""

    productId: PyObjectId
    isDefault: bool = False  # OpciÃ³n pre-seleccionada
    priceAdjustment: float = 0.0  # Costo extra si elige esta opciÃ³n
    availableModifiers: List[ComboModifier] = []  # Modificadores permitidos


class ComboGiftOption(BaseModel):
    """Producto elegible como regalo al comprar el combo."""

    productId: PyObjectId


class ComboSlot(BaseModel):
    """Listado de productos a elegir (nombre libre definido por el negocio)."""

    id: str  # UUID generado
    name: str  # "Plato Fuerte", "Batidos", "Entrantes" (escrito por el negocio)
    description: Optional[str] = None

    # Productos disponibles (pueden ser de diferentes categorÃ­as)
    options: List[ComboOption]

    # Reglas de selecciÃ³n
    minSelections: int = 1  # MÃ­nimo a elegir
    maxSelections: int = 1  # MÃ¡ximo a elegir
    isFree: bool = False  # Si es gratis, no suma al precio del combo

    displayOrder: int = 0  # Orden de visualizaciÃ³n


class Combo(BaseModel):
    """
    Combo personalizable de productos.
    El precio se calcula sumando los productos elegidos.
    El negocio puede aplicar descuento en % o cantidad fija.
    """

    id: PyObjectId = Field(alias="_id")
    branchId: PyObjectId
    name: str
    description: str
    image: Optional[str] = None  # OPCIONAL - si no existe, frontend genera composiciÃ³n

    # Slots (listados de productos)
    slots: List[ComboSlot]

    # Discount (solo uno aplica)
    discountType: str = "none"  # "none" | "percentage" | "fixed"
    discountValue: float = 0.0  # Valor del descuento (% o cantidad fija)

    # Regalos opcionales (selecciÃ³n del cliente al armar el combo)
    giftOptions: List[ComboGiftOption] = []

    currency: str = "USD"

    # Metadata
    availability: bool = True
    categoryId: Optional[PyObjectId] = None  # CategorÃ­a del combo (opcional)
    createdAt: datetime = Field(default_factory=datetime.utcnow)
    updatedAt: datetime = Field(default_factory=datetime.utcnow)

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


class VariantOption(BaseModel):
    """OpciÃ³n individual dentro de una lista de variantes."""

    id: str  # UUID generado
    name: str  # "Grande", "Extra queso", "Sin cebolla"
    priceAdjustment: float = 0.0  # Costo adicional/descuento


class VariantList(BaseModel):
    """Lista de variantes reutilizable por sucursal."""

    id: PyObjectId = Field(alias="_id")
    branchId: PyObjectId  # Pertenece a la sucursal
    name: str  # "TamaÃ±os", "Extras", "Ingredientes"
    description: Optional[str] = None
    options: List[VariantOption]  # Opciones disponibles
    createdAt: datetime
    updatedAt: datetime

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


# =============================================================================
# Menu OCR Models
# =============================================================================


class MenuOcrStatus(str):
    """Enum for menu OCR processing status."""

    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


class BranchMenu(BaseModel):
    """Menu OCR data for a branch (one image per branch)."""

    id: PyObjectId = Field(alias="_id")
    branchId: PyObjectId  # Unique per branch
    image: str  # Relative S3 path
    isActive: bool = True
    ocrStatus: str = "pending"  # MenuOcrStatus: "pending" | "processing" | "done" | "failed"
    ocrError: Optional[str] = None  # Error message (truncated to 500 chars)
    quality: Optional[Dict[str, Any]] = None  # OCR quality metrics
    lines: List[Dict[str, Any]] = []  # OCR lines: {text, conf, box} with box = 4 normalized points (0-1)
    tokens: List[str] = []  # Tokenized text for keyword search
    trigrams: List[str] = []  # 3-grams for fuzzy matching
    processingStartedAt: Optional[datetime] = None
    createdAt: datetime
    updatedAt: datetime

    class Config:
        populate_by_name = True
        json_encoders = {datetime: lambda v: v.isoformat(), ObjectId: str}


__all__ = [
    "User",
    "SavedAddress",
    "Business",
    "Coordinates",
    "TimeRange",
    "DaySchedule",
    "TemporaryStatus",
    "BranchSchedule",
    "Branch",
    "Subcategory",
    "Category",
    "ProductCategory",
    "Product",
    "ShowcaseItem",
    "Showcase",
    "SmsOcr",
    "PaymentMethod",
    "WalletTransaction",
    "WalletBalance",
    "StripePaymentLink",
    "BranchInvitation",
    "BusinessAccess",
    "AndroidConfig",
    "IosConfig",
    "MaintenanceConfig",
    "AppConfig",
    "BusinessAppConfig",
    "CourierAppConfig",
    "Feedback",
    "Survey",
    "SurveyQuestion",
    "SurveyResponse",
    "QuestionResponse",
    "FavoriteCart",
    "VariantOption",
    "VariantList",
    "ClickedItem",
    "Search",
    "ChatMessage",
    "DraftOrder",
    "DraftOrderItem",
    "BranchLike",
    "Tutorial",
    "ComboModifier",
    "ComboOption",
    "ComboGiftOption",
    "ComboSlot",
    "Combo",
    "MenuOcrStatus",
    "BranchMenu",
]

