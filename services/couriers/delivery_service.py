"""Operaciones del mensajero sobre pedidos: presencia, ubicación en vivo y asignación manual."""

from datetime import datetime, timedelta
from typing import Optional

from bson import ObjectId
from graphql import GraphQLError

from domain.orders import GeoPoint, OrderLocationUpdate
from repositories.orders_repository import (
    COURIER_ACTIVE_ORDER_STATUSES,
    delivery_persons_repo,
    order_locations_repo,
    orders_repo,
)
from services.couriers.presence_store import set_courier_presence
from services.orders.service import order_service


async def set_online_status(delivery_person, is_online: bool) -> None:
    await delivery_persons_repo.update_online_status(delivery_person.id, is_online)

    coords = None
    try:
        if delivery_person.currentLocation and delivery_person.currentLocation.coordinates:
            coords = delivery_person.currentLocation.coordinates
    except Exception:
        coords = None

    if is_online:
        has_coords = bool(coords) and len(coords) >= 2
        set_courier_presence(
            str(delivery_person.id),
            online=True,
            longitude=coords[0] if has_coords else None,
            latitude=coords[1] if has_coords else None,
        )
    else:
        set_courier_presence(str(delivery_person.id), online=False)


async def record_location(
    delivery_person,
    order_id: str,
    longitude: float,
    latitude: float,
    speed: Optional[float] = None,
    heading: Optional[float] = None,
) -> None:
    """Guarda la ubicación del mensajero solo si el pedido sigue activo y asignado a él."""
    order = await orders_repo.get_by_id(order_id)
    if (
        not order
        or order.status not in COURIER_ACTIVE_ORDER_STATUSES
        or not order.deliveryPersonId
        or str(order.deliveryPersonId) != str(delivery_person.id)
    ):
        raise GraphQLError("El pedido no está activo o no está asignado", extensions={"code": "ORDER_NOT_ACTIVE"})
    # Revalida con un update condicional: la lectura de arriba pudo quedar vieja si
    # el pedido se reasignó o cerró justo ahora.
    if not await orders_repo.courier_holds_order(order_id, str(delivery_person.id)):
        raise GraphQLError("El pedido no está activo o no está asignado", extensions={"code": "ORDER_NOT_ACTIVE"})

    await delivery_persons_repo.update_location(delivery_person.id, longitude, latitude)
    await delivery_persons_repo.update_online_status(delivery_person.id, True)

    set_courier_presence(
        str(delivery_person.id),
        online=True,
        longitude=longitude,
        latitude=latitude,
        order_id=order_id,
    )

    await order_locations_repo.create(
        OrderLocationUpdate(
            _id=str(ObjectId()),
            orderId=order_id,
            deliveryPersonId=delivery_person.id,
            location=GeoPoint(type="Point", coordinates=[longitude, latitude]),
            timestamp=datetime.utcnow(),
            speed=speed,
            heading=heading,
        )
    )

    # Solo se movió el chofer: no se publica en branch_updates (branchOrderUpdated), que es
    # para cambios de estado o de pago; la sucursal sigue al chofer por delivery_location.
    await order_service._emit_tracking_event(order, publish_to_branch=False)

    # Alimenta `delivery_location:{orderId}`, que consume la app de negocios para el mapa en
    # vivo del chofer; sin esto la subscription delivery_location_updated queda vacía.
    from schema.orders.subscriptions import publish_delivery_location

    await publish_delivery_location(
        order_id,
        {
            "orderId": order_id,
            "longitude": longitude,
            "latitude": latitude,
            "timestamp": datetime.utcnow(),
        },
    )


async def assign_manually(order_id: str, delivery_person_id: str, estimated_minutes: Optional[int]):
    """Asignación por un admin; devuelve el pedido o lanza si no se pudo asignar."""
    estimated_time = datetime.utcnow() + timedelta(minutes=estimated_minutes or 30)

    order = await orders_repo.assign_delivery_person(order_id, delivery_person_id, estimated_time)
    if not order:
        raise Exception("Error al asignar repartidor")

    await delivery_persons_repo.assign_order(delivery_person_id, order_id)

    # Push al chofer: nadie más le avisa de que tiene un pedido nuevo.
    from services.couriers.courier_push import notify_courier_assigned_by_admin

    await notify_courier_assigned_by_admin(order)
    return order
