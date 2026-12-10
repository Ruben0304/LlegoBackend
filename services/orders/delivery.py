"""Entrega: mensajero, recogida, código de entrega y liquidación en efectivo."""

import asyncio
import json
import logging
import uuid
from datetime import datetime, timedelta
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from domain.orders import (
    DeliveryPerson,
    Order,
    OrderActor,
    OrderComment,
    OrderStatus,
    PaymentStatus,
)
from repositories.cash_settlement_repository import cash_settlements_repo
from services.access.access_checker import access_checker
from services.access.courier_access import CourierNotApprovedError
from utils import rate_limit
from services.orders.common import (  # noqa: F401  (se reexportan)
    MAX_DELIVERY_CODE_ATTEMPTS,
    MAX_ITEM_QUANTITY,
    MAX_ORDER_COMMENT_CHARS,
    MAX_ORDER_QUANTITY,
    VEHICLE_REQUIRED_MESSAGE,
    OrderValidationError,
)

from services.orders.common import *  # noqa: F401,F403

logger = logging.getLogger(__name__)


class OrderDeliveryMixin:
    """Entrega: mensajero, recogida, código de entrega y liquidación en efectivo."""

    async def _require_delivery_person(self, user_id: str) -> DeliveryPerson:
        """Registro de mensajero del usuario; ya no se crea al primer uso.

        Antes cualquier usuario autenticado quedaba registrado como mensajero en
        su primera operación de chofer. Ahora los registros nacen al aprobar una
        solicitud COURIER del registro de socios (o, para admin/manager, en
        `services.access.courier_access.require_courier`, que los resolvers llaman antes
        de llegar aquí). Sin registro, COURIER_NOT_APPROVED.
        """
        dp = await self.delivery_repo.get_by_user_id(user_id)
        if dp is None:
            raise CourierNotApprovedError()
        return dp

    @staticmethod
    def _generate_delivery_verification_code() -> str:
        # 6-digit code, enough entropy for delivery handoff while still user-friendly.
        return f"{uuid.uuid4().int % 1_000_000:06d}"

    async def accept_delivery(self, order_id: str, user_id: str) -> Order:
        """Backward-compatible courier accept entrypoint."""
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        # Preferred flow: courier accepts before payment.
        if order.status == OrderStatus.AWAITING_DELIVERY_ACCEPTANCE:
            return await self.accept_order_for_payment(order_id, user_id)

        # Idempotency: if the order is already in a post-acceptance status and
        # this courier is the assigned delivery person, return the current state.
        # This handles retries when the first response was lost in transit.
        if order.status in {
            OrderStatus.PENDING_PAYMENT,
            OrderStatus.ACCEPTED,
            OrderStatus.PREPARING,
            OrderStatus.READY_FOR_PICKUP,
            OrderStatus.ON_THE_WAY,
        }:
            delivery_person = await self.delivery_repo.get_by_user_id(user_id)
            if delivery_person and order.deliveryPersonId and self._ids_equal(
                order.deliveryPersonId, delivery_person.id
            ):
                print(f"[COURIER] accept_delivery idempotent return — already accepted, status={order.status.value}")
                return order

        # Legacy flow support: assign courier once order is ready for pickup.
        if order.status not in {OrderStatus.READY_FOR_PICKUP, OrderStatus.PREPARING}:
            raise ValueError("El pedido no esta listo para recogida")

        delivery_person = await self._require_delivery_person(user_id)

        if order.deliveryPersonId and not self._ids_equal(
            order.deliveryPersonId, delivery_person.id
        ):
            raise ValueError("El pedido ya tiene un repartidor asignado")

        if not delivery_person.vehicleType:
            raise ValueError(VEHICLE_REQUIRED_MESSAGE)

        if delivery_person.currentOrderId and not self._ids_equal(
            delivery_person.currentOrderId, order_id
        ):
            raise ValueError("Ya tienes un pedido en curso")

        if not order.deliveryPersonId:
            estimated_time = datetime.utcnow() + timedelta(minutes=30)
            await self.orders_repo.assign_delivery_person(
                order_id, delivery_person.id, estimated_time
            )

        if not delivery_person.currentOrderId:
            await self.delivery_repo.assign_order(delivery_person.id, order_id)

        refreshed = await self.orders_repo.get_by_id(order_id)
        if not refreshed:
            raise ValueError("Error al actualizar asignacion de mensajero")
        return refreshed

    async def ensure_courier_holds_order(self, order_id: str, delivery_person_id: str) -> None:
        """Valida de forma atomica (update condicional) que el mensajero sigue asignado
        a un pedido activo; la usa updateDeliveryLocation antes de guardar la posicion."""
        if not await self.orders_repo.courier_holds_order(order_id, str(delivery_person_id)):
            raise OrderValidationError(
                "El pedido no está activo o no está asignado", "ORDER_NOT_ACTIVE"
            )

    async def _release_courier_tracking(self, order_id: str, courier_id: str) -> None:
        """Al quitarle el pedido a un mensajero: borra su posicion en vivo de ese pedido
        (Redis) y su currentOrderId si aun apunta a el. Nunca lanza."""

        def _clear_presence() -> None:
            client = rate_limit.redis_client
            if client is None:
                return
            # Misma clave que schema/orders/mutations.py:_redis_key_courier_location.
            key = f"presence:courier:{courier_id}:loc"
            raw = client.get(key)
            # Solo si la posicion es de este pedido (el mensajero puede estar ya en otro)
            if raw and json.loads(raw).get("orderId") == order_id:
                client.delete(key)

        try:
            await self.delivery_repo.clear_current_order(courier_id, order_id)
            await asyncio.to_thread(_clear_presence)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "No se pudo limpiar el tracking del chofer %s en el pedido %s: %s",
                courier_id,
                order_id,
                exc,
            )

    async def confirm_pickup(self, order_id: str, user_id: str) -> Order:
        """Confirm order pickup from store (delivery person action)."""
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        if order.status not in {
            OrderStatus.ACCEPTED,
            OrderStatus.PREPARING,
            OrderStatus.READY_FOR_PICKUP,
        }:
            raise ValueError("El pedido no esta listo para recogida")

        delivery_person = await self.delivery_repo.get_by_user_id(user_id)
        if not delivery_person or not self._ids_equal(
            delivery_person.id, order.deliveryPersonId
        ):
            raise ValueError("No autorizado")

        if delivery_person.currentOrderId and not self._ids_equal(
            delivery_person.currentOrderId, order_id
        ):
            # Only block if the other order is genuinely still active
            other_order = await self.orders_repo.get_by_id(
                str(delivery_person.currentOrderId)
            )
            if other_order and other_order.status not in {
                OrderStatus.DELIVERED,
                OrderStatus.CANCELLED,
            }:
                raise ValueError("Ya tienes otro pedido en curso")

        needs_assign = not delivery_person.currentOrderId or not self._ids_equal(
            delivery_person.currentOrderId, order_id
        )

        # Primero el cambio de estado (exige que siga siendo su pedido): si lo
        # desasignaron entre la lectura y aqui, no se le fija currentOrderId.
        picked_up = await self.update_status(
            order_id,
            OrderStatus.ON_THE_WAY,
            OrderActor.DELIVERY,
            "Pedido recogido, en camino",
            expected_delivery_person_id=str(delivery_person.id),
        )
        if needs_assign:
            await self.delivery_repo.assign_order(delivery_person.id, order_id)
        return picked_up

    async def confirm_delivery(
        self, order_id: str, user_id: str, delivery_code: str
    ) -> Order:
        """Confirm order delivery (delivery person action)."""
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        if order.status != OrderStatus.ON_THE_WAY:
            raise ValueError("El pedido no esta en camino")

        delivery_person = await self.delivery_repo.get_by_user_id(user_id)
        if not delivery_person or not self._ids_equal(
            delivery_person.id, order.deliveryPersonId
        ):
            raise ValueError("No autorizado")

        await self._check_delivery_code(order_id, order, delivery_code)

        # El cambio de estado exige que siga siendo su pedido; el cobro en efectivo va en
        # la misma escritura y liberar al mensajero solo ocurre si esa escritura pasa.
        is_cash = await self._is_cash_payment_method(order.paymentMethod)
        delivered = await self.update_status(
            order_id,
            OrderStatus.DELIVERED,
            OrderActor.DELIVERY,
            "Pedido entregado",
            extra_fields={"paymentStatus": PaymentStatus.COMPLETED.value} if is_cash else None,
            expected_delivery_person_id=str(delivery_person.id),
        )

        # Complete delivery
        await self.delivery_repo.complete_delivery(delivery_person.id)
        await self._record_cash_settlement(order_id, order)
        return delivered

    async def _record_cash_settlement(self, order_id: str, order: Order) -> None:
        """Anota la comisión pendiente de un pedido entregado en efectivo (idempotente).

        Un fallo aquí no puede impedir la entrega, que ya ocurrió: se loguea y sigue.
        shortcut: la comisión es serviceCharge (no hay otro cálculo por pedido), y
        deliveryEarnings no se rellena porque no existe fórmula definida.
        """
        try:
            if await self._is_cash_payment_method(order.paymentMethod):
                await cash_settlements_repo.create_for_order(order, order.deliveryPersonId)
        except Exception:
            logger.error(
                "No se pudo registrar la liquidación de efectivo del pedido %s",
                order_id,
                exc_info=True,
            )

    async def _check_delivery_code(self, order_id: str, order: Order, delivery_code: str) -> None:
        """Comprueba el código que da el cliente, con un máximo de intentos por pedido
        (antes se podía probar a fuerza bruta: 300 intentos en 4 s). Colección aparte para
        no tocar el modelo Order. El conteo es atómico en la base, sin leer y luego
        escribir: varias peticiones simultáneas no pueden saltarse el límite."""
        expected_code = (order.deliveryVerificationCode or "").strip()
        provided_code = (delivery_code or "").strip()
        if not expected_code:
            raise ValueError("No hay codigo de entrega generado para este pedido")
        from clients.mongodb_client import get_database

        intentos = get_database()["delivery_code_attempts"]
        clave = str(order_id)
        if provided_code == expected_code:
            # Código correcto: se canjea solo si el contador no está agotado. Se crea
            # el contador si no existía, sin consumir fallo.
            if not await self._puede_canjear_codigo(intentos, clave):
                raise ValueError(
                    "Demasiados intentos con el código de entrega. Pide ayuda a soporte."
                )
            return

        # Un único find_one_and_update: filtro `failed < 5` e incremento se aplican
        # sobre el mismo documento bajo el bloqueo de MongoDB. Ninguna petición
        # concurrente lee un valor intermedio ni se cuela entre comprobar e
        # incrementar: el límite lo impone la base, no la aplicación. Si el documento
        # no existe, el upsert lo crea ya incrementado ("no existe" cuenta como 0).
        if not await self._intento_fallido(intentos, clave):
            raise ValueError(
                "Demasiados intentos con el código de entrega. Pide ayuda a soporte."
            )
        raise ValueError("Codigo de entrega incorrecto")

    async def _intento_fallido(self, intentos, clave: str) -> bool:
        """Incrementa el contador si queda margen. Devuelve False si ya está agotado.

        Dos upserts simultáneos compiten por insertar el _id: uno gana y el otro
        recibe DuplicateKeyError; ese reintenta sin upsert y ya compite con el
        documento creado, bajo el mismo filtro del límite."""
        filtro = {"_id": clave, "failed": {"$lt": MAX_DELIVERY_CODE_ATTEMPTS}}
        cambio = {"$inc": {"failed": 1}}
        # AFTER: sin él, un upsert que crea el contador devuelve None y parecería agotado.
        try:
            return (
                await intentos.find_one_and_update(
                    filtro, cambio, upsert=True, return_document=ReturnDocument.AFTER
                )
            ) is not None
        except DuplicateKeyError:
            return (
                await intentos.find_one_and_update(
                    filtro, cambio, return_document=ReturnDocument.AFTER
                )
            ) is not None

    async def _puede_canjear_codigo(self, intentos, clave: str) -> bool:
        """True si el contador no está agotado; crea el documento en 0 si no existe."""
        filtro = {"_id": clave, "failed": {"$lt": MAX_DELIVERY_CODE_ATTEMPTS}}
        try:
            await intentos.find_one_and_update(
                filtro, {"$setOnInsert": {"failed": 0}}, upsert=True
            )
        except DuplicateKeyError:
            pass
        return await intentos.find_one(filtro) is not None

    async def unlock_delivery_code(self, order_id: str, reason: str) -> Order:
        """Soporte vuelve a permitir el código de entrega tras agotar los intentos (A10).

        Antes no había forma: el pedido se quedaba sin poder entregarse. Deja constancia
        en los comentarios del pedido para que se vea quién y por qué."""
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("Indica el motivo del desbloqueo")
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")
        from clients.mongodb_client import get_database

        await get_database()["delivery_code_attempts"].delete_one({"_id": str(order_id)})
        comentario = OrderComment(
            id=str(uuid.uuid4()),
            author=OrderActor.SYSTEM,
            message=f"Soporte desbloqueó el código de entrega: {reason[:MAX_ORDER_COMMENT_CHARS]}",
            timestamp=datetime.utcnow(),
        )
        return await self.orders_repo.add_comment(order_id, comentario) or order

    async def deliver_pickup_order(
        self, order_id: str, user_id: str, delivery_code: str
    ) -> Order:
        """La tienda entrega un pedido de recogida con el código del cliente.

        Antes no había camino: el pedido se quedaba en READY_FOR_PICKUP porque solo el
        chofer podía pasarlo a ON_THE_WAY y luego a DELIVERED.
        """
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")
        if getattr(order, "deliveryMode", None) != "pickup":
            raise ValueError("Este pedido no es de recogida en tienda")
        if order.status != OrderStatus.READY_FOR_PICKUP:
            raise ValueError("El pedido no está listo para recoger")
        await access_checker.require_branch_access(user_id, str(order.branchId))
        await self._check_delivery_code(order_id, order, delivery_code)

        if await self._is_cash_payment_method(order.paymentMethod):
            await self.orders_repo.update_payment_status(
                order_id, PaymentStatus.COMPLETED
            )
        delivered = await self.update_status(
            order_id, OrderStatus.DELIVERED, OrderActor.BUSINESS, "Pedido recogido en la tienda"
        )
        await self._record_cash_settlement(order_id, order)
        return delivered
