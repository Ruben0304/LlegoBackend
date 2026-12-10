"""GraphQL type definitions for AppConfig entity."""
import strawberry
from datetime import datetime
from typing import Optional


@strawberry.type
class AndroidConfigType:
    """Android app version configuration."""
    min_version: str = strawberry.field(name="minVersion", description="Minimum version allowed")
    current_version: str = strawberry.field(name="currentVersion", description="Latest available version")
    update_url: str = strawberry.field(name="updateUrl", description="URL to download the update")
    store_url: str = strawberry.field(name="storeUrl", description="Google Play Store URL")
    app_size: str = strawberry.field(name="appSize", description="App size (e.g., '25 MB')")
    apk_sha256: Optional[str] = strawberry.field(
        name="apkSha256", default=None,
        description="SHA-256 (64 hex minúsculas) del APK de updateUrl; null = sin checksum"
    )


@strawberry.type
class IosConfigType:
    """iOS app version configuration."""
    min_version: str = strawberry.field(name="minVersion", description="Minimum version allowed")
    current_version: str = strawberry.field(name="currentVersion", description="Latest available version")
    store_url: str = strawberry.field(name="storeUrl", description="App Store URL")


@strawberry.type
class MaintenanceConfigType:
    """Maintenance mode configuration."""
    enabled: bool = strawberry.field(description="Whether maintenance mode is active")
    message: Optional[str] = strawberry.field(description="Message to display during maintenance")


@strawberry.type
class AppConfigType:
    """App version and configuration management for customer app."""
    id: str
    android: AndroidConfigType
    ios: IosConfigType
    maintenance: MaintenanceConfigType
    update_message: Optional[str] = strawberry.field(name="updateMessage", description="Message to show when update is available")
    changelog: Optional[str] = strawberry.field(description="Release notes")
    release_date: datetime = strawberry.field(name="releaseDate", description="Date of the latest release")


@strawberry.type
class BusinessAppConfigType:
    """App version and configuration management for business/merchant app."""
    id: str
    android: AndroidConfigType
    ios: IosConfigType
    maintenance: MaintenanceConfigType
    update_message: Optional[str] = strawberry.field(name="updateMessage", description="Message to show when update is available")
    changelog: Optional[str] = strawberry.field(description="Release notes")
    release_date: datetime = strawberry.field(name="releaseDate", description="Date of the latest release")


@strawberry.type
class CourierAppConfigType:
    """Versiones y mantenimiento de la app de choferes (AppMensajeros)."""
    id: str
    android: AndroidConfigType
    ios: IosConfigType
    maintenance: MaintenanceConfigType
    update_message: Optional[str] = strawberry.field(name="updateMessage", description="Message to show when update is available")
    changelog: Optional[str] = strawberry.field(description="Release notes")
    release_date: datetime = strawberry.field(name="releaseDate", description="Date of the latest release")


def courier_app_config_to_type(config) -> CourierAppConfigType:
    """Modelo de dominio → tipo GraphQL (mismo mapeo que las otras dos apps)."""
    return CourierAppConfigType(
        id=config.id,
        android=AndroidConfigType(
            min_version=config.android.minVersion,
            current_version=config.android.currentVersion,
            update_url=config.android.updateUrl,
            store_url=config.android.storeUrl,
            app_size=config.android.appSize,
            apk_sha256=config.android.apkSha256
        ),
        ios=IosConfigType(
            min_version=config.ios.minVersion,
            current_version=config.ios.currentVersion,
            store_url=config.ios.storeUrl
        ),
        maintenance=MaintenanceConfigType(
            enabled=config.maintenance.enabled,
            message=config.maintenance.message
        ),
        update_message=config.updateMessage,
        changelog=config.changelog,
        release_date=config.releaseDate
    )


@strawberry.type
class PlatformFeaturesType:
    """Funciones que dependen de la configuración del backend, no de cada sucursal.

    La app de negocios las usa para mostrar u ocultar ajustes que hoy no tendrían
    efecto (p. ej. activar QvaPay en una sucursal mientras QvaPay está apagado).
    """

    qvapay_enabled: bool = strawberry.field(
        name="qvapayEnabled", description="QvaPay se ofrece a los clientes"
    )
    usdt_enabled: bool = strawberry.field(
        name="usdtEnabled", description="USDT (TronDealer) se ofrece a los clientes"
    )
    cash_kyc_enabled: bool = strawberry.field(
        name="cashKycEnabled", description="La verificación de identidad para pagos en efectivo está activa"
    )
