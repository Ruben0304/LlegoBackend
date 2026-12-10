"""GraphQL mutations for Orders."""

from datetime import datetime, timedelta
import json
from typing import Optional

import strawberry
from bson import ObjectId
from graphql import GraphQLError
from pymongo.errors import DuplicateKeyError
from strawberry.types import Info

from domain.orders import (
    BranchDeliveryRequest,
    DeliveryRequestStatus,
    GeoPoint,
    OrderActor,
    OrderLocationUpdate,
    OrderStatus,
)
from repositories import branches_repo
from repositories.orders_repository import (
    COURIER_ACTIVE_ORDER_STATUSES,
    branch_delivery_requests_repo,
    delivery_persons_repo,
    order_locations_repo,
    orders_repo,
)
from repositories.vehicle_repository import vehicles_repo
from services.access.access_checker import access_checker
from services.access.courier_access import require_courier
from services.orders.service import OrderValidationError, order_service
from utils.graphql_auth import apply_optional_jwt, require_auth, require_role
from utils import rate_limit as _rl
from utils.rate_limit import rate_limit_graphql

# Estados a los que el negocio puede mover un pedido con updateOrderStatus. El
# resto tiene su propio flujo con validaciones (aceptar, rechazar, pago,
# entrega con codigo...) y no debe saltarse por aqui.
BUSINESS_UPDATABLE_STATUSES = {
    OrderStatus.PREPARING,
    OrderStatus.READY_FOR_PICKUP,
    OrderStatus.ON_THE_WAY,
}

from .inputs import (
    AddOrderCommentInput,
    AssignDeliveryPersonInput,
    CreateOrderInput,
    ModifyOrderItemsInput,
    ResubmitOrderInput,
    RequestBranchLinkInput,
    RespondBranchLinkInput,
    UpdateDeliveryLocationInput,
    UpdateOrderStatusInput,
)
from .types import (
    BranchDeliveryRequestType,
    OrderStatusEnum,
    OrderType,
    branch_delivery_request_to_type,
    order_to_type,
)

COURIER_PRESENCE_TTL_SECONDS = 45


def _redis_key_courier_online(delivery_person_id: str) -> str:
    return f"presence:courier:{delivery_person_id}:online"


def _redis_key_courier_location(delivery_person_id: str) -> str:
    return f"presence:courier:{delivery_person_id}:loc"


def _redis_set_courier_presence(
    delivery_person_id: str,
    *,
    online: bool,
    longitude: Optional[float] = None,
    latitude: Optional[float] = None,
    order_id: Optional[str] = None,
) -> None:
    """
    Best-effort presence write.

    We use Redis TTL so couriers naturally "fall offline" if the app stops sending updates.
    This function must never raise (GraphQL mutation should still work without Redis).
    """
    if _rl.redis_client is None:
        return
    try:
        if not online:
            _rl.redis_client.delete(
                _redis_key_courier_online(delivery_person_id),
                _redis_key_courier_location(delivery_person_id),
            )
            return

        now_iso = datetime.utcnow().isoformat()
        _rl.redis_client.setex(
            _redis_key_courier_online(delivery_person_id),
            COURIER_PRESENCE_TTL_SECONDS,
            "1",
        )

        if longitude is None or latitude is None:
            return

        payload = {
            "type": "Point",
            "coordinates": [float(longitude), float(latitude)],
            "timestamp": now_iso,
        }
        if order_id:
            payload["orderId"] = str(order_id)

        _rl.redis_client.setex(
            _redis_key_courier_location(delivery_person_id),
            COURIER_PRESENCE_TTL_SECONDS,
            json.dumps(payload, default=str),
        )
    except Exception:
        # Best-effort only
        return


# Cuánto espera un segundo intento con la misma clave a que el primero cree el pedido
ESPERA_CLAVE_S = 8.0


def _claves_pedido():
    from clients.mongodb_client import get_database

    return get_database()["order_idempotency"]


async def _reclamar_clave_pedido(user_id: str, idempotency_key: str):
    """Reserva la clave antes de crear el pedido. Devuelve (clave, pedido ya creado o None).

    Si la clave ya existe con su pedido, se devuelve ese pedido. Si otro intento la reservó
    y aún no terminó (doble toque), se espera hasta ESPERA_CLAVE_S a que termine para
    devolver el mismo pedido; si no termina, se pide esperar en vez de crear otro.
    """
    import asyncio
    from datetime import datetime

    from pymongo.errors import DuplicateKeyError

    clave = f"{user_id}:{idempotency_key.strip()[:100]}"
    try:
        await _claves_pedido().insert_one({"_id": clave, "orderId": None, "createdAt": datetime.utcnow()})
        return clave, None
    except DuplicateKeyError:
        for _ in range(int(ESPERA_CLAVE_S / 0.25) + 1):
            previa = await _claves_pedido().find_one({"_id": clave})
            if previa is None:
                # El primer intento falló y soltó la clave: este puede crearlo
                return await _reclamar_clave_pedido(user_id, idempotency_key)
            if previa.get("orderId"):
                pedido = await orders_repo.get_by_id(previa["orderId"])
                if pedido is not None:
                    return None, pedido
            await asyncio.sleep(0.25)
        raise Exception("Tu pedido se está procesando. Espera unos segundos y revisa Mis pedidos.")


async def _soltar_clave_pedido(clave):
    if clave:
        await _claves_pedido().delete_one({"_id": clave, "orderId": None})


@strawberry.type
class OrderMutation:
    # Customer mutations
    @strawberry.mutation(description="Crear nuevo pedido")
    async def create_order(
        self, info: Info, input: CreateOrderInput, jwt: str
    ) -> OrderType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")
        rate_limit_graphql(info, "orders_write")  # 20/min por usuario

        clave = None
        if input.idempotencyKey:
            clave, existente = await _reclamar_clave_pedido(user_id, input.idempotencyKey)
            if existente is not None:
                return order_to_type(existente)

        try:
            fulfillment_type = "DELIVERY"
            pickup_branch_id = None
            pickup_window_id = None
            if input.fulfillment:
                fulfillment_type = input.fulfillment.type.value
                pickup_branch_id = input.fulfillment.pickupBranchId
                pickup_window_id = input.fulfillment.pickupWindowId

            delivery_address = None
            if input.deliveryAddress:
                delivery_address = {
                    "street": input.deliveryAddress.street,
                    "city": input.deliveryAddress.city,
                    "reference": input.deliveryAddress.reference,
                    "latitude": input.deliveryAddress.latitude,
                    "longitude": input.deliveryAddress.longitude,
                    # Delivery instruction fields (Uber Eats / Glovo style)
                    "addressType": input.deliveryAddress.addressType.value,
                    "buildingName": input.deliveryAddress.buildingName,
                    "floor": input.deliveryAddress.floor,
                    "apartment": input.deliveryAddress.apartment,
                    "deliveryInstructions": input.deliveryAddress.deliveryInstructions,
                }

            order = await order_service.create_order(
                customer_id=user_id,
                branch_id=input.branchId,
                items=[
                    {
                        "itemType": i.itemType.value,
                        "productId": i.productId,
                        "comboId": i.comboId,
                        "comboSelections": [
                            {
                                "slotId": selection.slotId,
                                "selectedOptions": [
                                    {
                                        "productId": selected.productId,
                                        "quantity": selected.quantity,
                                        "modifiers": [
                                            {"name": modifier.name}
                                            for modifier in selected.modifiers
                                        ],
                                    }
                                    for selected in selection.selectedOptions
                                ],
                            }
                            for selection in i.comboSelections
                        ],
                        "showcaseId": i.showcaseId,
                        "description": i.description,
                        "quantity": i.quantity,
                    }
                    for i in input.items
                ],
                delivery_address=delivery_address,
                payment_method=input.paymentMethod,
                payment_intent_id=input.paymentIntentId,
                promo_code=input.promoCode,
                initial_comment=input.comments,
                fulfillment_type=fulfillment_type,
                pickup_branch_id=pickup_branch_id,
                pickup_window_id=pickup_window_id,
                scheduled_for=input.scheduledFor,
            )
            if clave:
                await _claves_pedido().update_one({"_id": clave}, {"$set": {"orderId": str(order.id)}})
            return order_to_type(order)
        except OrderValidationError as e:
            await _soltar_clave_pedido(clave)
            raise GraphQLError(str(e), extensions={"code": e.code})
        except ValueError as e:
            await _soltar_clave_pedido(clave)
            raise Exception(str(e))
        except Exception:
            await _soltar_clave_pedido(clave)
            raise

    @strawberry.mutation(description="Aceptar modificaciones de la tienda")
    async def accept_order_modifications(
        self, info: Info, orderId: str, jwt: str
    ) -> OrderType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        try:
            order = await order_service.accept_modifications(orderId, user_id)
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.mutation(description="Editar y reenviar pedido al estado inicial")
    async def resubmit_order(
        self, info: Info, input: ResubmitOrderInput, jwt: str
    ) -> OrderType:
        user_id = require_auth(jwt, info)

        try:
            mapped_items = None
            if input.items:
                mapped_items = [
                    {
                        "itemType": i.itemType.value,
                        "productId": i.productId,
                        "comboId": i.comboId,
                        "comboSelections": [
                            {
                                "slotId": selection.slotId,
                                "selectedOptions": [
                                    {
                                        "productId": selected.productId,
                                        "quantity": selected.quantity,
                                        "modifiers": [
                                            {"name": modifier.name}
                                            for modifier in selected.modifiers
                                        ],
                                    }
                                    for selected in selection.selectedOptions
                                ],
                            }
                            for selection in i.comboSelections
                        ],
                        "showcaseId": i.showcaseId,
                        "description": i.description,
                        "quantity": i.quantity,
                    }
                    for i in input.items
                ]
            order = await order_service.resubmit_order(
                input.orderId, user_id, mapped_items, input.comment
            )
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.mutation(description="Rechazar modificaciones y cancelar pedido")
    async def reject_order_modifications(
        self, info: Info, orderId: str, jwt: str
    ) -> OrderType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        try:
            order = await order_service.reject_modifications(orderId, user_id)
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.mutation(description="Cancelar pedido")
    async def cancel_order(
        self, info: Info, orderId: str, jwt: str, reason: Optional[str] = None
    ) -> OrderType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")
        rate_limit_graphql(info, "orders_write")  # 20/min por usuario

        try:
            order = await order_service.cancel_order(orderId, user_id, reason)
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.mutation(description="Añadir comentario al pedido")
    async def add_order_comment(
        self, info: Info, input: AddOrderCommentInput, jwt: str
    ) -> OrderType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        try:
            order = await order_service.add_comment(
                input.orderId, user_id, input.message
            )
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.mutation(description="Calificar pedido después de entrega")
    async def rate_order(
        self,
        info: Info,
        orderId: str,
        rating: int,
        jwt: str,
        comment: Optional[str] = None,
    ) -> OrderType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        try:
            order = await order_service.rate_order(orderId, user_id, rating, comment)
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    # Business mutations
    @strawberry.mutation(
        description="Aceptar pedido. Si se proporciona deliveryFee, el branch establece manualmente el precio de envío."
    )
    async def accept_order(
        self,
        info: Info,
        orderId: str,
        estimatedMinutes: int,
        jwt: str,
        deliveryFee: Optional[float] = None,
    ) -> OrderType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        try:
            order = await order_service.accept_order(
                orderId, estimatedMinutes, user_id, delivery_fee_override=deliveryFee
            )
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.mutation(description="Rechazar pedido")
    async def reject_order(
        self, info: Info, orderId: str, reason: str, jwt: str
    ) -> OrderType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        try:
            order = await order_service.reject_order(orderId, reason, user_id)
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.mutation(description="Modificar items del pedido")
    async def modify_order_items(
        self, info: Info, input: ModifyOrderItemsInput, jwt: str
    ) -> OrderType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        try:
            order = await order_service.modify_order_items(
                input.orderId,
                [
                    {
                        "itemType": i.itemType.value,
                        "productId": i.productId,
                        "comboId": i.comboId,
                        "comboSelections": [
                            {
                                "slotId": selection.slotId,
                                "selectedOptions": [
                                    {
                                        "productId": selected.productId,
                                        "quantity": selected.quantity,
                                        "modifiers": [
                                            {"name": modifier.name}
                                            for modifier in selected.modifiers
                                        ],
                                    }
                                    for selected in selection.selectedOptions
                                ],
                            }
                            for selection in i.comboSelections
                        ],
                        "showcaseId": i.showcaseId,
                        "description": i.description,
                        "quantity": i.quantity,
                    }
                    for i in input.items
                ],
                input.reason,
                user_id,
            )
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.mutation(description="Actualizar estado del pedido")
    async def update_order_status(
        self, info: Info, input: UpdateOrderStatusInput, jwt: str
    ) -> OrderType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        try:
            order = await orders_repo.get_by_id(input.orderId)
            if not order:
                raise ValueError("Pedido no encontrado")
            new_status = OrderStatus(input.status.value)

            # Antes cualquier usuario autenticado podia mover cualquier pedido
            # (p. ej. marcar el suyo como aceptado sin pagar, o entregado sin
            # codigo). Ahora cada actor solo puede lo que le toca.
            if info.context.get("user_role") == "admin":
                order = await order_service.update_status(
                    input.orderId, new_status, OrderActor.SYSTEM, input.message
                )
                return order_to_type(order)

            has_access, _ = await access_checker.check_branch_access(
                user_id, str(order.branchId)
            )
            if has_access:
                if new_status not in BUSINESS_UPDATABLE_STATUSES:
                    raise ValueError(
                        f"El negocio no puede pasar el pedido a {new_status.value} "
                        "desde aqui"
                    )
                order = await order_service.update_status(
                    input.orderId, new_status, OrderActor.BUSINESS, input.message
                )
                return order_to_type(order)

            # App de mensajeros: "Cancelar pedido" devuelve el pedido a espera.
            # Se enruta al flujo propio, que ademas limpia el mensajero asignado
            # (antes quedaba puesto y el pedido no lo podia tomar nadie mas).
            # Es una operacion de chofer: exige mensajero aprobado, igual que
            # rejectOrderForPayment (services/access/courier_access.py).
            if new_status == OrderStatus.AWAITING_DELIVERY_ACCEPTANCE:
                await require_courier(info, user_id)
                order = await order_service.reject_order_for_payment(
                    input.orderId, user_id
                )
                return order_to_type(order)

            raise ValueError("No autorizado para cambiar el estado de este pedido")
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.mutation(description="Marcar pedido como listo para recoger")
    async def mark_order_ready(self, info: Info, orderId: str, jwt: str) -> OrderType:
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")
        if not user_id:
            raise Exception("Usuario no autenticado")

        try:
            order = await orders_repo.get_by_id(orderId)
            if not order:
                raise ValueError("Pedido no encontrado")
            has_access, error_msg = await access_checker.check_branch_access(
                user_id, str(order.branchId)
            )
            if not has_access:
                raise ValueError(error_msg or "No autorizado para este pedido")

            order = await order_service.update_status(
                orderId,
                OrderStatus.READY_FOR_PICKUP,
                OrderActor.BUSINESS,
                "Pedido listo para recoger",
            )
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    # Delivery person mutations
    @strawberry.mutation(description="Marcar al mensajero como conectado/desconectado (presencia en Redis)")
    async def set_delivery_online_status(
        self,
        info: Info,
        isOnline: bool,
        jwt: str,
    ) -> bool:
        user_id = require_auth(jwt, info)

        delivery_person = await require_courier(info, user_id)

        await delivery_persons_repo.update_online_status(delivery_person.id, isOnline)

        coords = None
        try:
            if delivery_person.currentLocation and delivery_person.currentLocation.coordinates:
                coords = delivery_person.currentLocation.coordinates
        except Exception:
            coords = None

        if isOnline:
            longitude = coords[0] if coords and len(coords) >= 2 else None
            latitude = coords[1] if coords and len(coords) >= 2 else None
            _redis_set_courier_presence(
                str(delivery_person.id),
                online=True,
                longitude=longitude,
                latitude=latitude,
            )
        else:
            _redis_set_courier_presence(str(delivery_person.id), online=False)

        return True

    @strawberry.mutation(
        description="Aceptar pedido antes del pago para habilitar el cobro"
    )
    async def accept_order_for_payment(
        self, info: Info, orderId: str, jwt: str
    ) -> OrderType:
        user_id = require_auth(jwt, info)
        await require_courier(info, user_id)

        try:
            order = await order_service.accept_order_for_payment(orderId, user_id)
            return order_to_type(order)
        except Exception as e:
            print(f"[COURIER] accept_order_for_payment error: {type(e).__name__}: {e}")
            raise Exception(str(e))

    @strawberry.mutation(
        description="Rechazar pedido previo al pago y liberarlo para otro mensajero"
    )
    async def reject_order_for_payment(
        self, info: Info, orderId: str, jwt: str
    ) -> OrderType:
        user_id = require_auth(jwt, info)
        await require_courier(info, user_id)

        try:
            order = await order_service.reject_order_for_payment(orderId, user_id)
            return order_to_type(order)
        except Exception as e:
            print(f"[COURIER] reject_order_for_payment error: {type(e).__name__}: {e}")
            raise Exception(str(e))

    @strawberry.mutation(description="Aceptar pedido para entrega")
    async def accept_delivery(self, info: Info, orderId: str, jwt: str) -> OrderType:
        user_id = require_auth(jwt, info)
        await require_courier(info, user_id)

        try:
            order = await order_service.accept_delivery(orderId, user_id)
            return order_to_type(order)
        except Exception as e:
            print(f"[COURIER] accept_delivery error: {type(e).__name__}: {e}")
            raise Exception(str(e))

    @strawberry.mutation(description="Confirmar recogida del pedido")
    async def confirm_pickup(self, info: Info, orderId: str, jwt: str) -> OrderType:
        user_id = require_auth(jwt, info)
        await require_courier(info, user_id)

        try:
            order = await order_service.confirm_pickup(orderId, user_id)
            return order_to_type(order)
        except Exception as e:
            print(f"[COURIER] confirm_pickup error: {type(e).__name__}: {e}")
            raise Exception(str(e))

    @strawberry.mutation(description="Actualizar ubicación durante la entrega")
    async def update_delivery_location(
        self, info: Info, input: UpdateDeliveryLocationInput, jwt: str
    ) -> bool:
        user_id = require_auth(jwt, info)

        delivery_person = await require_courier(info, user_id)

        order = await orders_repo.get_by_id(input.orderId)
        if (
            not order
            or order.status not in COURIER_ACTIVE_ORDER_STATUSES
            or not order.deliveryPersonId
            or str(order.deliveryPersonId) != str(delivery_person.id)
        ):
            raise GraphQLError("El pedido no está activo o no está asignado", extensions={"code": "ORDER_NOT_ACTIVE"})
        # Revalida con un update condicional: la lectura de arriba pudo quedar vieja si
        # el pedido se reasignó o cerró justo ahora.
        if not await orders_repo.courier_holds_order(input.orderId, str(delivery_person.id)):
            raise GraphQLError("El pedido no está activo o no está asignado", extensions={"code": "ORDER_NOT_ACTIVE"})

        # Update delivery person location
        await delivery_persons_repo.update_location(
            delivery_person.id, input.longitude, input.latitude
        )
        await delivery_persons_repo.update_online_status(delivery_person.id, True)

        _redis_set_courier_presence(
            str(delivery_person.id),
            online=True,
            longitude=input.longitude,
            latitude=input.latitude,
            order_id=input.orderId,
        )

        # Create location update record
        location_update = OrderLocationUpdate(
            _id=str(ObjectId()),
            orderId=input.orderId,
            deliveryPersonId=delivery_person.id,
            location=GeoPoint(
                type="Point", coordinates=[input.longitude, input.latitude]
            ),
            timestamp=datetime.utcnow(),
            speed=input.speed,
            heading=input.heading,
        )
        await order_locations_repo.create(location_update)

        # Emit tracking event for real-time subscription. Solo se movio el
        # chofer: no se publica en branch_updates (branchOrderUpdated), que es
        # para cambios de estado o de pago; la sucursal sigue al chofer por
        # delivery_location (abajo).
        await order_service._emit_tracking_event(order, publish_to_branch=False)

        # Alimentar el canal `delivery_location:{orderId}` que consume la app de
        # negocios para el mapa en vivo del chofer. La subscription
        # delivery_location_updated escucha ahí; sin esto el mapa queda vacío.
        from schema.orders.subscriptions import publish_delivery_location

        await publish_delivery_location(
            input.orderId,
            {
                "orderId": input.orderId,
                "longitude": input.longitude,
                "latitude": input.latitude,
                "timestamp": datetime.utcnow(),
            },
        )

        return True

    @strawberry.mutation(description="Confirmar entrega completada")
    async def confirm_delivery(
        self, info: Info, orderId: str, deliveryCode: str, jwt: str
    ) -> OrderType:
        user_id = require_auth(jwt, info)
        await require_courier(info, user_id)

        try:
            order = await order_service.confirm_delivery(orderId, user_id, deliveryCode)
            return order_to_type(order)
        except Exception as e:
            print(f"[COURIER] confirm_delivery error: {type(e).__name__}: {e}")
            raise Exception(str(e))

    @strawberry.mutation(
        description="La tienda entrega un pedido de recogida en tienda con el código del cliente"
    )
    async def deliver_pickup_order(
        self, info: Info, orderId: str, deliveryCode: str, jwt: str
    ) -> OrderType:
        user_id = require_auth(jwt, info)
        try:
            order = await order_service.deliver_pickup_order(orderId, user_id, deliveryCode)
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    # Admin mutations
    @strawberry.mutation(description="Asignar repartidor manualmente")
    async def assign_delivery_person(
        self, info: Info, input: AssignDeliveryPersonInput, jwt: str
    ) -> OrderType:
        require_role(jwt, info, ["admin"])

        estimated_minutes = input.estimatedMinutes or 30
        estimated_time = datetime.utcnow() + timedelta(minutes=estimated_minutes)

        order = await orders_repo.assign_delivery_person(
            input.orderId, input.deliveryPersonId, estimated_time
        )

        if not order:
            raise Exception("Error al asignar repartidor")

        await delivery_persons_repo.assign_order(input.deliveryPersonId, input.orderId)

        # Push al chofer: nadie más le avisa de que tiene un pedido nuevo.
        from services.couriers.courier_push import notify_courier_assigned_by_admin

        await notify_courier_assigned_by_admin(order)

        return order_to_type(order)

    # Branch-delivery person link mutations
    @strawberry.mutation(
        description="Solicitar vinculación a una sucursal como repartidor"
    )
    async def request_branch_link(
        self, info: Info, input: RequestBranchLinkInput, jwt: str
    ) -> BranchDeliveryRequestType:
        user_id = require_auth(jwt, info)
        delivery_person = await require_courier(info, user_id)

        # Verify branch exists
        branch = await branches_repo.get_by_id(input.branchId)
        if not branch:
            raise Exception("Sucursal no encontrada")

        # Prevent duplicate requests
        existing = await branch_delivery_requests_repo.get_existing(
            delivery_person.id, input.branchId
        )
        if existing:
            if existing.status == DeliveryRequestStatus.PENDING:
                raise Exception("Ya tienes una solicitud pendiente para esta sucursal")
            if existing.status == DeliveryRequestStatus.ACCEPTED:
                raise Exception("Ya estás vinculado a esta sucursal")

        now = datetime.utcnow()
        request = BranchDeliveryRequest(
            _id=str(ObjectId()),
            deliveryPersonId=delivery_person.id,
            branchId=input.branchId,
            status=DeliveryRequestStatus.PENDING,
            message=input.message,
            createdAt=now,
            updatedAt=now,
        )
        # The get_existing() check above has a residual race window against a
        # concurrent duplicate request — the partial unique index on
        # (deliveryPersonId, branchId, status=pending) is the real guard, and
        # a lost race surfaces here as a DuplicateKeyError instead of a raw
        # 500-style error.
        try:
            created = await branch_delivery_requests_repo.create(request)
        except DuplicateKeyError:
            raise Exception("Ya tienes una solicitud pendiente para esta sucursal")
        return branch_delivery_request_to_type(created)

    @strawberry.mutation(
        description="Responder a una solicitud de vinculación (manager)"
    )
    async def respond_branch_link_request(
        self, info: Info, input: RespondBranchLinkInput, jwt: str
    ) -> BranchDeliveryRequestType:
        user_id = require_auth(jwt, info)

        req = await branch_delivery_requests_repo.get_by_id(input.requestId)
        if not req:
            raise Exception("Solicitud no encontrada")

        if req.status != DeliveryRequestStatus.PENDING:
            raise Exception("Esta solicitud ya fue respondida")

        # Verify user is a manager of the branch
        branch = await branches_repo.get_by_id(req.branchId)
        if not branch:
            raise Exception("Sucursal no encontrada")
        if str(user_id) not in {str(mid) for mid in branch.managerIds}:
            raise Exception("No tienes permiso para responder esta solicitud")

        new_status = (
            DeliveryRequestStatus.ACCEPTED
            if input.accept
            else DeliveryRequestStatus.REJECTED
        )

        # update_status() only applies when the document is still "pending"
        # (atomic compare-and-swap) — a concurrent response that got there
        # first makes this return None instead of overwriting it.
        updated_req = await branch_delivery_requests_repo.update_status(
            input.requestId, new_status, user_id
        )
        if updated_req is None:
            raise Exception("Esta solicitud ya fue respondida")

        if updated_req.status == DeliveryRequestStatus.ACCEPTED and branch.useAppMessaging:
            await delivery_persons_repo.add_linked_branch(
                req.deliveryPersonId, req.branchId
            )

        return branch_delivery_request_to_type(updated_req)

    @strawberry.mutation(description="Cancelar solicitud de vinculación propia")
    async def cancel_branch_link_request(
        self, info: Info, requestId: str, jwt: str
    ) -> bool:
        user_id = require_auth(jwt, info)
        delivery_person = await require_courier(info, user_id)

        req = await branch_delivery_requests_repo.get_by_id(requestId)
        if not req:
            raise Exception("Solicitud no encontrada")
        if str(req.deliveryPersonId) != str(delivery_person.id):
            raise Exception("No tienes permiso para cancelar esta solicitud")
        if req.status != DeliveryRequestStatus.PENDING:
            raise Exception("Solo se pueden cancelar solicitudes pendientes")

        updated_req = await branch_delivery_requests_repo.update_status(
            requestId, DeliveryRequestStatus.REJECTED, user_id
        )
        if updated_req is None:
            raise Exception("Esta solicitud ya fue respondida")
        return True

    @strawberry.mutation(
        description=(
            "Empuja la presencia/ubicación de un mensajero (admin/manager). "
            "Útil para simulación y testing del mapa en vivo cuando no hay "
            "mensajeros reales conectados. Auto-crea el delivery_person si no existe."
        )
    )
    async def admin_push_courier_location(
        self,
        info: Info,
        deliveryPersonId: str,
        longitude: float,
        latitude: float,
        jwt: str,
        isOnline: bool = True,
        orderId: Optional[str] = None,
        name: Optional[str] = None,
        vehicleType: Optional[str] = None,
    ) -> bool:
        """
        Admin-only: write a courier presence + location entry directly to Redis.
        If `deliveryPersonId` does not exist in `delivery_persons`, a stub document
        is upserted so the live-map subscription can join name/avatar/vehicle.

        Cleared by passing `isOnline: false` (deletes the Redis keys).
        """
        require_role(jwt, info, ["admin", "manager"])

        from domain.orders import DeliveryPerson, GeoPoint, VehicleType
        # Auto-create the delivery_persons doc if missing so the snapshot enrichment
        # finds name/avatar/vehicleType.
        existing = await delivery_persons_repo.get_by_id(deliveryPersonId)
        if existing is None:
            try:
                vt = VehicleType(vehicleType) if vehicleType else None
            except Exception:
                vt = None
            now = datetime.utcnow()
            stub_user_id = str(ObjectId())  # synthetic user id; not linked to real user
            stub = DeliveryPerson(
                _id=deliveryPersonId,
                userId=stub_user_id,
                name=name or f"Sim {deliveryPersonId[-6:]}",
                phone=None,
                vehicleType=vt,
                profileImageUrl=None,
                isActive=True,
                isOnline=isOnline,
                currentLocation=GeoPoint(
                    type="Point", coordinates=[float(longitude), float(latitude)]
                ),
                createdAt=now,
                updatedAt=now,
            )
            try:
                await delivery_persons_repo.create(stub)
            except Exception:
                # Race or duplicate — safe to ignore, snapshot will just lack profile data
                pass
        else:
            # Keep Mongo-side fields fresh (online flag + last location).
            try:
                await delivery_persons_repo.update_online_status(
                    existing.id, isOnline
                )
                if isOnline:
                    await delivery_persons_repo.update_location(
                        existing.id, float(longitude), float(latitude)
                    )
            except Exception:
                pass

        # Best-effort write to Redis (the same path real couriers use).
        _redis_set_courier_presence(
            str(deliveryPersonId),
            online=isOnline,
            longitude=float(longitude) if isOnline else None,
            latitude=float(latitude) if isOnline else None,
            order_id=orderId,
        )
        return True

    @strawberry.mutation(description="Forzar cambio de estado (admin)")
    async def force_order_status(
        self, info: Info, orderId: str, status: OrderStatusEnum, reason: str, jwt: str
    ) -> OrderType:
        require_role(jwt, info, ["admin"])

        try:
            order = await order_service.update_status(
                orderId,
                OrderStatus(status.value),
                OrderActor.SYSTEM,
                f"Estado forzado por admin: {reason}",
                force=True,
            )
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.mutation(
        description="Desbloquear el código de entrega tras agotar los intentos (admin o soporte)"
    )
    async def unlock_delivery_code(
        self, info: Info, orderId: str, reason: str, jwt: str
    ) -> OrderType:
        require_role(jwt, info, ["admin", "manager"])
        try:
            order = await order_service.unlock_delivery_code(orderId, reason)
            return order_to_type(order)
        except ValueError as e:
            raise Exception(str(e))

    @strawberry.mutation(description="Vincular un vehículo del catálogo al perfil del mensajero")
    async def link_vehicle(
        self,
        info: Info,
        vehicle_id: str,
        jwt: str,
    ) -> bool:
        """Set the courier's active vehicle. Replaces any previously linked vehicle."""
        user_id = require_auth(jwt, info)
        delivery_person = await require_courier(info, user_id)

        vehicle = await vehicles_repo.get_by_id(vehicle_id)
        if vehicle is None or not vehicle.isActive:
            raise GraphQLError("Vehículo no encontrado o inactivo")

        now = datetime.utcnow()
        await delivery_persons_repo._get_collection().update_one(
            {"_id": ObjectId(delivery_person.id)},
            {
                "$set": {
                    "vehicleId": str(vehicle.id),
                    "vehicleType": vehicle.slug.value,
                    "updatedAt": now,
                }
            },
        )
        return True
