"""GraphQL query resolvers for Orders."""

from datetime import datetime
from typing import List, Optional, Tuple

import strawberry
from graphql import GraphQLError
from strawberry.types import Info

from core.config import settings
from domain.orders import (
    DeliveryPerson,
    DeliveryRequestStatus,
    OrderStatus,
    VehicleType,
)
from repositories import branches_repo, users_repo
from repositories.orders_repository import (
    branch_delivery_requests_repo,
    orders_repo,
)
from repositories.vehicle_repository import vehicles_repo
from services.access.access_checker import access_checker
from services.access.courier_access import require_courier
from services.orders.delivered_orders_query_service import delivered_orders_query_service
from services.orders.service import order_service
from utils.graphql_auth import apply_optional_jwt, require_auth, require_role

from .inputs import DeliveredOrdersFilterInput
from .types import (
    CurrencyRevenueType,
    BranchDeliveryRequestType,
    CoordinatesType,
    CourierPresenceType,
    DashboardStatsType,
    DeliveredOrderFinalStatusEnum,
    DeliveredOrdersConnectionType,
    DeliveredOrdersEdgeType,
    DeliveredOrdersPageInfoType,
    DeliveredOrderType,
    DeliveryFeeEstimateType,
    DeliveryRequestStatusEnum,
    OrdersConnectionType,
    OrderStatsType,
    OrderStatusEnum,
    OrderTrackingType,
    OrderType,
    TopProductType,
    VehicleTypeGQL,
    branch_delivery_request_to_type,
    estimate_delivery_fee,
    order_to_type,
)
from services.couriers.courier_presence import get_courier_presence_snapshot


@strawberry.type
class DeliveryPersonStatsType:
    totalDeliveries: int
    totalEarnings: float
    totalDistanceKm: float
    avgDurationMin: float
    avgRating: float


# Posición por defecto (Ciudad de México, `MapScreen.kt`) con la que AppMensajeros
# sondeaba availableOrdersForDelivery sin GPS. No es una posición real y las versiones
# ya publicadas la siguen mandando: se trata como "sin posición" para no buscar
# pedidos allí ni pintar al chofer en México en el mapa de Panel Admin.
_LEGACY_NO_GPS_LAT_LNG = (19.4326, -99.1332)


def _courier_poll_position(
    latitude: Optional[float], longitude: Optional[float]
) -> Optional[Tuple[float, float]]:
    """`(lat, lng)` real del sondeo del chofer, o None si no la conoce."""
    if latitude is None or longitude is None:
        return None
    legacy_lat, legacy_lng = _LEGACY_NO_GPS_LAT_LNG
    if abs(latitude - legacy_lat) < 1e-6 and abs(longitude - legacy_lng) < 1e-6:
        return None
    return (latitude, longitude)


async def _require_branch_access_or_admin(
    info: Info, user_id: str, branch_id: str
) -> None:
    """Pedidos de una sucursal: solo su staff (owner/managers/invitados) o staff
    de plataforma (admin/manager, igual que admin_orders)."""
    if info.context.get("user_role") in ("admin", "manager"):
        return
    has_access, error_msg = await access_checker.check_branch_access(
        user_id, branch_id
    )
    if not has_access:
        raise Exception(error_msg or "No autorizado")


async def _require_courier(info: Info, user_id: str) -> DeliveryPerson:
    """Registro de mensajero del usuario, solo si puede operar como chofer.

    Antes era `_get_or_create_delivery_person` y le creaba el registro a
    cualquier usuario autenticado en su primera operación de chofer. Ahora hace
    falta ser mensajero aprobado (o admin/manager); si no, error
    COURIER_NOT_APPROVED. Ver services/access/courier_access.py.
    """
    return await require_courier(info, user_id)


@strawberry.type
class OrderQuery:
    @strawberry.field(description="Obtener mis pedidos con paginación")
    async def my_orders(
        self,
        info: Info,
        jwt: str,
        status: Optional[OrderStatusEnum] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> OrdersConnectionType:
        if limit is not None:
            limit = min(max(limit, 0), 200)  # tope: limit=100000 se aceptaba
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        status_filter = OrderStatus(status.value) if status else None
        orders, total = await orders_repo.get_by_customer(
            user_id, status_filter, limit, offset
        )

        return OrdersConnectionType(
            orders=[order_to_type(o) for o in orders],
            totalCount=total,
            hasMore=(offset + len(orders)) < total,
        )

    @strawberry.field(description="Obtener un pedido por ID")
    async def order(self, info: Info, id: str, jwt: str) -> Optional[OrderType]:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        order = await orders_repo.get_by_id(id)
        if not order:
            return None

        # Antes devolvia cualquier pedido (direccion, telefono, comprobantes) a
        # cualquier usuario autenticado.
        if not await order_service.user_can_access_order(
            order, user_id, info.context.get("user_role")
        ):
            raise Exception("No autorizado")

        return order_to_type(order)

    @strawberry.field(description="Obtener pedido por número de orden")
    async def order_by_number(
        self, info: Info, orderNumber: str, jwt: str
    ) -> Optional[OrderType]:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        order = await orders_repo.get_by_order_number(orderNumber)
        if not order:
            return None

        if not await order_service.user_can_access_order(
            order, user_id, info.context.get("user_role")
        ):
            raise Exception("No autorizado")

        return order_to_type(order)

    @strawberry.field(description="Tracking completo de un pedido")
    async def order_tracking(
        self, info: Info, orderId: str, jwt: str
    ) -> Optional[OrderTrackingType]:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        try:
            tracking = await order_service.get_order_tracking(orderId, user_id)

            store_loc = tracking["storeLocation"]
            delivery_loc = tracking["deliveryLocation"]
            dp_loc = tracking.get("deliveryPersonLocation")

            return OrderTrackingType(
                order=order_to_type(tracking["order"]),
                storeLocation=CoordinatesType(
                    type="Point",
                    coordinates=[store_loc["longitude"], store_loc["latitude"]],
                ),
                deliveryLocation=CoordinatesType(
                    type="Point",
                    coordinates=[delivery_loc["longitude"], delivery_loc["latitude"]],
                ),
                deliveryPersonLocation=CoordinatesType(
                    type="Point", coordinates=[dp_loc["longitude"], dp_loc["latitude"]]
                )
                if dp_loc
                else None,
                estimatedMinutes=tracking.get("estimatedMinutes"),
                distanceKm=tracking.get("distanceKm"),
            )
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.field(description="Pedidos de una sucursal")
    async def branch_orders(
        self,
        info: Info,
        branchId: str,
        jwt: str,
        status: Optional[OrderStatusEnum] = None,
        fromDate: Optional[datetime] = None,
        toDate: Optional[datetime] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> OrdersConnectionType:
        if limit is not None:
            limit = min(max(limit, 0), 200)  # tope: limit=100000 se aceptaba
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        await _require_branch_access_or_admin(info, user_id, branchId)

        status_filter = OrderStatus(status.value) if status else None
        orders, total = await orders_repo.get_by_branch(
            branchId, status_filter, fromDate, toDate, limit, offset
        )

        return OrdersConnectionType(
            orders=[order_to_type(o) for o in orders],
            totalCount=total,
            hasMore=(offset + len(orders)) < total,
        )

    @strawberry.field(
        description=(
            "Pedidos activos (iniciados pero no cancelados ni entregados). "
            "Si se pasa branchId, filtra por esa sucursal; si no, retorna de todas."
        )
    )
    async def active_orders(
        self,
        info: Info,
        jwt: str,
        branchId: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> OrdersConnectionType:
        if limit is not None:
            limit = min(max(limit, 0), 200)  # tope: limit=100000 se aceptaba
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        if branchId:
            await _require_branch_access_or_admin(info, user_id, branchId)
        elif info.context.get("user_role") not in ("admin", "manager"):
            # Sin branchId devuelve pedidos de todas las sucursales: solo admin.
            raise Exception("No autorizado")
        orders, total = await orders_repo.get_active(
            branch_id=branchId, limit=limit, offset=offset
        )
        return OrdersConnectionType(
            orders=[order_to_type(o) for o in orders],
            totalCount=total,
            hasMore=(offset + len(orders)) < total,
        )

    @strawberry.field(
        description=(
            "(Admin) Pedidos de toda la plataforma con filtros libres — sin "
            "argumentos requeridos más allá del jwt. Sirve tanto para una cola "
            "'en vivo' (statusIn = estados activos, sin rango de fecha) como "
            "para historial (fromDate/toDate, cualquier status)."
        )
    )
    async def admin_orders(
        self,
        info: Info,
        jwt: str,
        statusIn: Optional[List[str]] = None,
        businessId: Optional[str] = None,
        branchId: Optional[str] = None,
        fromDate: Optional[datetime] = None,
        toDate: Optional[datetime] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> OrdersConnectionType:
        if limit is not None:
            limit = min(max(limit, 0), 200)  # tope: limit=100000 se aceptaba
        require_role(jwt, info, ["admin", "manager"])

        orders, total = await orders_repo.list_filtered(
            status_in=statusIn,
            business_id=businessId,
            branch_id=branchId,
            from_date=fromDate,
            to_date=toDate,
            limit=limit,
            offset=offset,
        )
        return OrdersConnectionType(
            orders=[order_to_type(o) for o in orders],
            totalCount=total,
            hasMore=(offset + len(orders)) < total,
        )

    @strawberry.field(
        description="(Admin) Tracking de un pedido, sin restricción de propiedad — solo admin/manager"
    )
    async def admin_order_tracking(
        self, info: Info, orderId: str, jwt: str
    ) -> Optional[OrderTrackingType]:
        require_role(jwt, info, ["admin", "manager"])

        try:
            tracking = await order_service.get_order_tracking(
                orderId, user_id="", bypass_authorization=True
            )

            store_loc = tracking["storeLocation"]
            delivery_loc = tracking["deliveryLocation"]
            dp_loc = tracking.get("deliveryPersonLocation")

            return OrderTrackingType(
                order=order_to_type(tracking["order"]),
                storeLocation=CoordinatesType(
                    type="Point",
                    coordinates=[store_loc["longitude"], store_loc["latitude"]],
                ),
                deliveryLocation=CoordinatesType(
                    type="Point",
                    coordinates=[delivery_loc["longitude"], delivery_loc["latitude"]],
                ),
                deliveryPersonLocation=CoordinatesType(
                    type="Point", coordinates=[dp_loc["longitude"], dp_loc["latitude"]]
                )
                if dp_loc
                else None,
                estimatedMinutes=tracking.get("estimatedMinutes"),
                distanceKm=tracking.get("distanceKm"),
            )
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.field(
        description=(
            "(Admin) Snapshot de mensajeros online y su última ubicación — mismo "
            "dato que alimenta la subscription couriers_presence_stream, pero como "
            "query de una sola vez para sondear por HTTP en vez de WebSocket."
        )
    )
    async def admin_couriers_presence(
        self, info: Info, jwt: str
    ) -> List[CourierPresenceType]:
        require_role(jwt, info, ["admin", "manager"])
        return await get_courier_presence_snapshot()

    @strawberry.field(description="Pedidos pendientes de una sucursal")
    async def pending_branch_orders(
        self, info: Info, branchId: str, jwt: str
    ) -> List[OrderType]:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        await _require_branch_access_or_admin(info, user_id, branchId)

        orders = await orders_repo.get_pending_by_branch(branchId)
        return [order_to_type(o) for o in orders]

    @strawberry.field(
        description=(
            "(Admin) Pedidos con dinero en riesgo que requieren seguimiento manual: "
            "pagados sin avanzar, pagos enviados sin confirmar, cancelados con pago, "
            "disputas."
        )
    )
    async def orders_requiring_attention(
        self, info: Info, jwt: str, limit: int = 50, offset: int = 0
    ) -> OrdersConnectionType:
        if limit is not None:
            limit = min(max(limit, 0), 200)  # tope: limit=100000 se aceptaba
        require_role(jwt, info, ["admin"])

        orders, total = await orders_repo.get_requiring_attention(
            limit=limit, offset=offset
        )
        return OrdersConnectionType(
            orders=[order_to_type(o) for o in orders],
            totalCount=total,
            hasMore=(offset + len(orders)) < total,
        )

    @strawberry.field(
        description=(
            "Pedidos disponibles para repartidores cerca. Sin latitude/longitude (el "
            "chofer aún no tiene GPS) un chofer libre no ve pedidos cercanos; uno "
            "vinculado ve los de sus sucursales igual."
        )
    )
    async def available_orders_for_delivery(
        self,
        info: Info,
        jwt: str,
        latitude: Optional[float] = None,
        longitude: Optional[float] = None,
        radiusKm: float = 5.0,
    ) -> List[OrderType]:
        user_id = require_auth(jwt, info)

        delivery_person = await _require_courier(info, user_id)
        position = _courier_poll_position(latitude, longitude)

        if delivery_person.linkedBranchIds:
            orders = list(
                await orders_repo.get_awaiting_delivery_acceptance_by_branches(
                    delivery_person.linkedBranchIds
                )
            )
        elif position is not None:
            lat, lng = position
            orders = list(
                await orders_repo.get_awaiting_delivery_acceptance_nearby(
                    lng, lat, radiusKm
                )
            )
        else:
            orders = []

        # Always prepend the courier's active delivery (if any) so the map pin
        # never disappears after acceptance — the frontend has ONE source of truth.
        current = None
        try:
            current = await orders_repo.get_current_delivery(str(delivery_person.id))
            if current is not None:
                existing_ids = {str(o.id) for o in orders}
                if str(current.id) not in existing_ids:
                    orders = [current] + orders
                    print(f"[COURIER] available_orders_for_delivery: prepended active delivery {current.id} status={current.status.value}")
        except Exception as e:
            print(f"[COURIER] available_orders_for_delivery: current delivery lookup failed: {e}")

        # AppMensajeros sondea esta query cada ~5 s con el mapa abierto: eso es
        # "estar en línea". Renueva la presencia en Redis (TTL 45 s) para que le
        # llegue la push de "nuevo pedido disponible" (services/couriers/courier_push.py)
        # y salga en el mapa de Panel Admin. Conserva el pedido en curso para no
        # pisar el orderId que escribe updateDeliveryLocation. Sin posición real
        # solo cuenta como en línea: no se escribe ninguna ubicación.
        from schema.orders.mutations import _redis_set_courier_presence

        _redis_set_courier_presence(
            str(delivery_person.id),
            online=True,
            longitude=position[1] if position else None,
            latitude=position[0] if position else None,
            order_id=str(current.id) if current is not None else None,
        )

        return [order_to_type(o) for o in orders]

    @strawberry.field(description="Pedido actual del repartidor")
    async def my_current_delivery(self, info: Info, jwt: str) -> Optional[OrderType]:
        user_id = require_auth(jwt, info)

        delivery_person = await _require_courier(info, user_id)

        order = await orders_repo.get_current_delivery(delivery_person.id)
        print(f"[COURIER] my_current_delivery user={user_id} dp={delivery_person.id} order={order.id if order else None} status={order.status.value if order else None}")
        return order_to_type(order) if order else None

    @strawberry.field(description="Historial de pedidos del repartidor autenticado")
    async def my_deliveries(
        self,
        info: Info,
        jwt: str,
        status: Optional[OrderStatusEnum] = None,
        page: int = 1,
        pageSize: int = 20,
    ) -> List[OrderType]:
        user_id = require_auth(jwt, info)

        delivery_person = await _require_courier(info, user_id)

        status_filter = status.value if status else None
        orders = await orders_repo.get_by_delivery_person(
            delivery_person.id, page, pageSize, status_filter
        )
        return [order_to_type(o) for o in orders]

    @strawberry.field(
        description=(
            "Historial cursor-based de pedidos entregados del repartidor autenticado"
        )
    )
    async def my_delivered_orders(
        self,
        info: Info,
        jwt: str,
        first: int = 20,
        after: Optional[str] = None,
        filter: Optional[DeliveredOrdersFilterInput] = None,
    ) -> DeliveredOrdersConnectionType:
        if first is not None:
            first = min(max(first, 0), 200)  # tope: limit=100000 se aceptaba
        try:
            user_id = require_auth(jwt, info)
        except Exception as e:
            raise GraphQLError(str(e), extensions={"code": "UNAUTHORIZED"})

        if not settings.courier_delivered_orders_v2_enabled:
            raise GraphQLError(
                "Funcionalidad no habilitada",
                extensions={"code": "FORBIDDEN"},
            )

        delivery_person = await _require_courier(info, user_id)

        try:
            result = await delivered_orders_query_service.list_for_courier(
                courier_id=str(delivery_person.id),
                first=first,
                after=after,
                from_date=filter.fromDate if filter else None,
                to_date=filter.toDate if filter else None,
                search=filter.search if filter else None,
                branch_id=filter.branchId if filter else None,
                city=filter.city if filter else None,
                include_fraud_hidden=False,
            )
        except ValueError as e:
            raise GraphQLError(str(e), extensions={"code": "BAD_USER_INPUT"})
        except GraphQLError:
            raise
        except Exception as e:
            raise GraphQLError(str(e), extensions={"code": "FORBIDDEN"})

        return DeliveredOrdersConnectionType(
            edges=[
                DeliveredOrdersEdgeType(
                    cursor=edge["cursor"],
                    node=DeliveredOrderType(
                        orderId=edge["node"]["orderId"],
                        orderNumber=edge["node"]["orderNumber"],
                        deliveredAt=edge["node"]["deliveredAt"],
                        merchantName=edge["node"]["merchantName"],
                        customerDisplayName=edge["node"]["customerDisplayName"],
                        addressSummary=edge["node"]["addressSummary"],
                        city=edge["node"]["city"],
                        visibleAmount=edge["node"]["visibleAmount"],
                        currency=edge["node"]["currency"],
                        finalStatus=DeliveredOrderFinalStatusEnum(
                            edge["node"]["finalStatus"]
                        ),
                        hasDeliveryEvidence=edge["node"]["hasDeliveryEvidence"],
                    ),
                )
                for edge in result["edges"]
            ],
            pageInfo=DeliveredOrdersPageInfoType(
                hasNextPage=result["pageInfo"]["hasNextPage"],
                endCursor=result["pageInfo"]["endCursor"],
            ),
            totalCount=result["totalCount"],
        )

    @strawberry.field(description="Estadísticas del repartidor autenticado")
    async def my_delivery_stats(self, info: Info, jwt: str) -> DeliveryPersonStatsType:
        user_id = require_auth(jwt, info)

        delivery_person = await _require_courier(info, user_id)

        stats = await orders_repo.get_delivery_person_stats(delivery_person.id)
        return DeliveryPersonStatsType(
            totalDeliveries=stats["totalDeliveries"],
            totalEarnings=stats["totalEarnings"],
            totalDistanceKm=stats["totalDistanceKm"],
            avgDurationMin=stats["avgDurationMin"],
            avgRating=stats["avgRating"],
        )

    @strawberry.field(description="Mis solicitudes de vinculación a sucursales")
    async def my_branch_link_requests(
        self,
        info: Info,
        jwt: str,
        status: Optional[DeliveryRequestStatusEnum] = None,
    ) -> List[BranchDeliveryRequestType]:
        user_id = require_auth(jwt, info)
        delivery_person = await _require_courier(info, user_id)

        status_filter = DeliveryRequestStatus(status.value) if status else None
        requests = await branch_delivery_requests_repo.get_by_delivery_person(
            delivery_person.id, status_filter
        )
        return [branch_delivery_request_to_type(r) for r in requests]

    @strawberry.field(
        description="Solicitudes de vinculación a una sucursal (para managers)"
    )
    async def branch_link_requests(
        self,
        info: Info,
        branchId: str,
        jwt: str,
        status: Optional[DeliveryRequestStatusEnum] = None,
    ) -> List[BranchDeliveryRequestType]:
        user_id = require_auth(jwt, info)

        branch = await branches_repo.get_by_id(branchId)
        if not branch:
            raise Exception("Sucursal no encontrada")
        if str(user_id) not in {str(mid) for mid in branch.managerIds}:
            raise Exception("No tienes permiso para ver estas solicitudes")

        status_filter = DeliveryRequestStatus(status.value) if status else None
        requests = await branch_delivery_requests_repo.get_by_branch(
            branchId, status_filter
        )
        return [branch_delivery_request_to_type(r) for r in requests]

    @strawberry.field(description="Estadísticas de pedidos")
    async def order_stats(
        self,
        info: Info,
        fromDate: datetime,
        toDate: datetime,
        jwt: str,
        branchId: Optional[str] = None,
    ) -> OrderStatsType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        # Sin sucursal son las cifras de toda la plataforma: solo admin. Con sucursal,
        # solo quien la gestiona (antes cualquier sesión veía las ventas de cualquiera).
        if info.context.get("user_role") != "admin":
            if not branchId:
                raise Exception("Acceso denegado: indica la sucursal")
            await access_checker.require_branch_access(user_id, branchId)

        stats = await orders_repo.get_stats(branchId, fromDate, toDate)

        return OrderStatsType(
            totalOrders=stats["totalOrders"],
            completedOrders=stats["completedOrders"],
            cancelledOrders=stats["cancelledOrders"],
            totalRevenue=stats["totalRevenue"],
            averageOrderValue=stats["averageOrderValue"],
            averageDeliveryTime=stats["averageDeliveryTime"],
            revenueByCurrency=[CurrencyRevenueType(**r) for r in stats.get("revenueByCurrency", [])],
        )

    @strawberry.field(
        description="Estimar precio de envío antes de crear el pedido. Usa la ubicación guardada del usuario autenticado."
    )
    async def estimate_delivery_fee(
        self,
        info: Info,
        branchId: str,
        jwt: str,
        subtotal: float = 0.0,
        latitude: Optional[float] = None,
        longitude: Optional[float] = None,
    ) -> DeliveryFeeEstimateType:
        """Con latitude y longitude se estima para esa dirección de entrega (la elegida en el
        carrito); sin ellas, para la ubicación guardada del usuario, como antes."""
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        if (latitude is None) != (longitude is None):
            raise Exception("Indica latitud y longitud juntas")

        if latitude is None:
            user = await users_repo.get_by_id(user_id)
            if not user:
                raise Exception("Usuario no encontrado")

            if not user.location or not user.location.get("coordinates"):
                raise Exception(
                    "No tienes una ubicación guardada. Actualiza tu ubicación para estimar el envío."
                )

            coords = user.location["coordinates"]  # [lon, lat]
            longitude = coords[0]
            latitude = coords[1]
        elif not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise Exception("Coordenadas no válidas")

        try:
            return await estimate_delivery_fee(
                branch_id=branchId,
                latitude=latitude,
                longitude=longitude,
                subtotal=subtotal,
            )
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.field(
        description="Retorna la tasa de cargo de servicio configurada en el servidor (fracción, ej: 0.10 = 10%)"
    )
    def get_service_fee_rate(self) -> float:
        return settings.service_fee_rate

    @strawberry.field(
        description="Tasa de cargo de servicio reducida tras ver videos promocionales (fracción, ej: 0.05 = 5%)"
    )
    def get_discounted_service_fee_rate(self) -> float:
        return settings.discounted_service_fee_rate

    @strawberry.field(
        description="Estadísticas del dashboard: ingresos (subtotal), pedidos completados/rechazados y productos más vendidos dado un rango de fechas"
    )
    async def dashboard_stats(
        self,
        info: Info,
        businessId: str,
        fromDate: datetime,
        toDate: datetime,
        jwt: str,
        branchId: Optional[str] = None,
    ) -> DashboardStatsType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        # Solo admin o quien gestiona ese negocio (y esa sucursal, si se pide una)
        if info.context.get("user_role") != "admin":
            await access_checker.require_business_access(user_id, businessId)
            if branchId:
                await access_checker.require_branch_access(user_id, branchId)

        stats = await orders_repo.get_dashboard_stats(businessId, fromDate, toDate, branchId)

        return DashboardStatsType(
            totalRevenue=stats["totalRevenue"],
            completedOrders=stats["completedOrders"],
            cancelledOrders=stats["cancelledOrders"],
            revenueByCurrency=[CurrencyRevenueType(**r) for r in stats.get("revenueByCurrency", [])],
            topProducts=[
                TopProductType(
                    productId=str(p["productId"]),
                    name=p["name"],
                    _image_path=p["imageUrl"],
                    totalQuantity=p["totalQuantity"],
                    totalRevenue=p["totalRevenue"],
                    currency=p.get("currency"),
                )
                for p in stats["topProducts"]
            ],
        )

    @strawberry.field(description="Pedidos de un cliente específico (admin/manager)")
    async def customer_orders(
        self,
        info: Info,
        user_id: str,
        jwt: str,
        status: Optional[OrderStatusEnum] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> OrdersConnectionType:
        if limit is not None:
            limit = min(max(limit, 0), 200)  # tope: limit=100000 se aceptaba
        require_role(jwt, info, ["admin", "manager"])
        status_filter = OrderStatus(status.value) if status else None
        orders, total = await orders_repo.get_by_customer(
            user_id, status_filter, limit, offset
        )
        return OrdersConnectionType(
            orders=[order_to_type(o) for o in orders],
            totalCount=total,
            hasMore=(offset + len(orders)) < total,
        )


    @strawberry.field(description="Listado de vehículos disponibles para mensajeros")
    async def vehicles(self, info: Info) -> List[VehicleTypeGQL]:
        """Return all active vehicles from the catalog."""
        all_vehicles = await vehicles_repo.get_all(active_only=True)
        return [
            VehicleTypeGQL(
                id=str(v.id),
                name=v.name,
                slug=v.slug.value,
                is_active=v.isActive,
            )
            for v in all_vehicles
        ]
