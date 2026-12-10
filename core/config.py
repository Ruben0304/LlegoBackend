"""Application configuration using pydantic-settings."""

from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # MongoDB Configuration
    mongodb_url: str
    mongodb_database: str = "llego"

    # Qdrant Configuration
    qdrant_host: str = "localhost"
    qdrant_port: int = 6333
    qdrant_grpc_port: int = 6334
    qdrant_api_key: str = ""  # Optional para Qdrant Cloud
    qdrant_https: bool = False  # True para producción/Railway
    qdrant_prefer_grpc: bool = (
        False  # False para conexiones públicas, True para red privada Railway
    )
    qdrant_timeout: int = 60  # Timeout en segundos - Aumentado para Railway cold starts

    # Gemini API Configuration
    gemini_api_key: str
    gemini_model: str = "gemini-2.5-flash"
    gemini_embedding_model: str = "gemini-embedding-001"
    embedding_dimension: int = 768
    gemini_timeout_ms: int = 2500

    # Cash KYC configuration
    cash_kyc_feature_enabled: bool = False
    cash_kyc_require_live_selfie: bool = True
    cash_kyc_default_min_confidence: float = 0.85
    cash_kyc_default_ttl_days: int = 30
    cash_kyc_max_auto_retries: int = 4
    cash_kyc_global_policy_version: str = "global-kyc-v1"

    # Pickup / Click & Collect rollout controls
    pickup_feature_enabled: bool = False
    # Comma-separated allowlists (optional). Empty means no restriction for that dimension.
    pickup_allowed_branch_ids: str = ""
    pickup_allowed_business_ids: str = ""

    # Courier delivered orders (cursor-based query rollout)
    courier_delivered_orders_v2_enabled: bool = True

    # Anthropic API Configuration (used by AI chat RAG pipeline)
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-haiku-4-5"

    # AI Assistant quota configuration
    ai_free_lifetime_limit: int = 2
    ai_pro_monthly_limit: int = 60
    ai_usage_collection: str = "ai_quota_usage"

    # Embedding Configuration
    # Embedding Configuration
    embedding_task_type: str = "RETRIEVAL_DOCUMENT"
    query_task_type: str = "RETRIEVAL_QUERY"

    # Auth Configuration
    google_client_id: str = "your-google-client-id"
    apple_client_id: str = "your-apple-client-id"
    # Optional explicit allowlist for Apple token audiences (comma-separated).
    # If empty, apple_client_id is used for backward compatibility.
    apple_allowed_audiences: str = ""
    jwt_secret: str = ""

    # Push Notifications - Bundle ID for APNs (can be different from auth bundle)
    apns_bundle_id: str = ""  # If empty, uses first apple_client_id
    apns_key_id: str = ""  # Key ID for push notifications (if different from auth)
    apns_private_key: str = ""  # Private key for push (.p8 content)
    apns_use_sandbox: bool = (
        True  # True for development/TestFlight, False for App Store
    )

    # Push Notifications - Firebase Cloud Messaging (Android)
    # Full JSON content of a Firebase service account key (Railway env var).
    # project_id is derived from this JSON; leave empty to disable FCM sending.
    fcm_service_account_json: str = ""

    # Apple Web Auth (for Android/Kotlin)
    apple_team_id: str = ""
    apple_key_id: str = ""
    apple_private_key: str = ""  # Contenido del .p8 (sin archivo)
    apple_web_service_id: str = ""
    apple_web_redirect_uri: str = ""
    # URLs de callback de la web a las que /apple/callback puede redirigir con el
    # JWT (separadas por comas). Es una lista blanca exacta: /apple/start rechaza
    # cualquier otro destino para que nadie pueda llevarse el token a su dominio.
    web_auth_callback_urls: str = (
        "https://llegoweb-production.up.railway.app/auth/callback"
    )

    # Transición: true = /apple/callback añade además ?token=JWT (apps publicadas); false = solo ?code=.
    apple_redirect_legacy_token: bool = False

    @property
    def web_auth_callback_url_list(self) -> list[str]:
        """Parse WEB_AUTH_CALLBACK_URLS (comma-separated) into a list."""
        return [
            url.strip()
            for url in self.web_auth_callback_urls.split(",")
            if url.strip()
        ]

    # CORS Configuration
    # Comma-separated list of allowed origins for web
    cors_origins_str: str = "http://localhost:3000"

    @property
    def cors_origins(self) -> list[str]:
        """Parse CORS origins from comma-separated string."""
        return [
            origin.strip()
            for origin in self.cors_origins_str.split(",")
            if origin.strip()
        ]

    # Secreto compartido con LlegoWeb (misma variable WEB_PROXY_SECRET en los dos
    # servicios). La web llama al backend desde su servidor y reenvía la IP del
    # navegador en X-Llego-Client-IP; esa IP solo se usa para el rate limit si la
    # petición trae este secreto en X-Llego-Proxy-Secret (utils/client_ip.py).
    # Vacío = nunca se acepta una IP reenviada.
    web_proxy_secret: str = ""

    # Environment
    # Por defecto "production": /docs, /redoc, /openapi.json y GraphiQL solo con ENVIRONMENT=development.
    environment: str = "production"  # "development" or "production"

    # Redis Configuration (for rate limiting)
    redis_url: str = "redis://localhost:6379"

    # Cache Configuration
    # CACHE_ENABLED: master switch for app cache (false = always hit Mongo/source)
    cache_enabled: bool = True
    # CACHE_ALL_ON_STARTUP: If true, preload all data at startup (no TTL, permanent until restart)
    # If false, use on-demand caching with TTL
    cache_all_on_startup: bool = False
    # CACHE_TTL: TTL in seconds for on-demand cache mode (only used when cache_all_on_startup=false)
    cache_ttl: int = 1800  # 30 minutes default
    # CACHE_PRESIGNED_URL_TTL: TTL for S3 presigned URLs (always uses TTL since URLs expire)
    cache_presigned_url_ttl: int = 3000  # 50 minutes (URLs expire in 60)

    # Shortcuts API Key (fixed, non-expiring, for iOS Shortcuts)
    shortcuts_api_key: str = ""

    # E2E sandbox (ver core/sandbox.py). Vacio = modo sandbox deshabilitado.
    e2e_sandbox_key: str = ""
    # Base de datos del sandbox. Vacio = "<mongodb_database>_e2e".
    e2e_database: str = ""
    # URLs objetivo de scripts/run_e2e.sh (solo las lee el script; declararlas
    # aqui evita que pydantic rechace el .env por "extra inputs").
    e2e_url_local: str = ""
    e2e_url_desplegado: str = ""

    # Stripe Configuration
    stripe_secret_key: str = ""
    stripe_publishable_key: str = ""
    stripe_webhook_secret: str = ""

    # QvaPay Configuration
    qvapay_app_id: str = ""
    qvapay_app_secret: str = ""
    # Secret token sent in X-QvaPay-Signature header by QvaPay webhooks.
    # Set this in QvaPay dashboard → App → Webhook secret.
    qvapay_webhook_secret: str = ""
    # Base URL for QvaPay callbacks (success/cancel)
    qvapay_base_url: str = ""  # e.g., https://api.yourdomain.com
    # Platform account PIN for automatic transfers (4 or 6 digits)
    qvapay_platform_pin: str = ""
    # Test amount for QvaPay invoices (0 = use real amount, >0 = use this test amount)
    qvapay_test_amount: float = 0.0
    # Deep link scheme for redirecting after payment (e.g., "llego://", "llegobusiness://")
    qvapay_success_deeplink: str = "llego://payment/success"
    qvapay_cancel_deeplink: str = "llego://payment/cancel"

    # TronDealer Configuration
    trondealer_api_key: str = ""
    trondealer_business_id: str = ""
    # HMAC-SHA256 secret used to verify TronDealer webhook signatures.
    trondealer_webhook_secret: str = ""
    # Optional comma-separated IP whitelist for TronDealer callback source IPs.
    trondealer_allowed_ips: str = ""
    # Contrato de USDT (TRC20) en TRON: solo los depositos de este token cuentan como pago.
    trondealer_usdt_contract: str = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"

    # Service fee rate charged on every order (e.g. 0.10 = 10%)
    service_fee_rate: float = 0.10

    # Reduced service fee rate applied after watching promotional videos
    discounted_service_fee_rate: float = 0.05

    # Admin API key for /admin/* endpoints (simple bearer token)
    admin_api_key: str = ""

    # AWS Configuration
    aws_access_key_id: str
    aws_default_region: str
    aws_endpoint_url: str
    aws_secret_access_key: str
    s3_bucket_name: str

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False


@lru_cache()
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()


settings = get_settings()
