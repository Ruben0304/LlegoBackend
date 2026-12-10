"""Eventos en tiempo real y notificaciones push del pedido."""

import logging
from datetime import datetime
from typing import Optional
from domain.orders import (
    Order,
    OrderActor,
    OrderStatus,
)
from repositories import (
    branches_repo,
    businesses_repo,
)

from services.orders.common import *  # noqa: F401,F403

logger = logging.getLogger(__name__)


class OrderNotificationsMixin:
    """Eventos en tiempo real y notificaciones push del pedido."""

    async def _publish_branch_order_event(
        self, order: Optional[Order], is_new: bool = False
    ) -> None:
        """Tiempo real para la app de negocios.

        - `newBranchOrder` (canal `branch:{branchId}`): pedido recien creado, o
          reenviado por el cliente (vuelve a PENDING_ACCEPTANCE y la tienda
          tiene que responder otra vez; la app suena con este canal).
        - `branchOrderUpdated` (canal `branch_updates:{branchId}`): cualquier
          cambio de estado o de pago posterior a la creacion.

        El pubsub es en memoria del proceso (schema/orders/subscriptions.py,
        context.md §5): publicar solo encola en colas sin limite, no espera red.
        Nunca rompe ni frena la operacion principal: un fallo solo se loguea.
        """
        if order is None:
            return
        try:
            from schema.orders.subscriptions import (
                publish_branch_order,
                publish_branch_order_update,
            )

            branch_id = str(order.branchId)
            if is_new:
                await publish_branch_order(branch_id, order)
                return
            await publish_branch_order_update(branch_id, order)
            if order.status == OrderStatus.PENDING_ACCEPTANCE:
                await publish_branch_order(branch_id, order)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "No se pudo publicar el evento de sucursal del pedido %s: %s",
                getattr(order, "id", "?"),
                exc,
            )

    async def publish_branch_order_changed(self, order_id: str) -> None:
        """Para quien cambia un pedido fuera de OrderService (webhooks de
        QvaPay/TronDealer): relee el pedido y avisa a la sucursal. Nunca lanza."""
        try:
            order = await self.orders_repo.get_by_id(str(order_id))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "No se pudo releer el pedido %s para publicarlo: %s", order_id, exc
            )
            return
        await self._publish_branch_order_event(order)

    async def _emit_tracking_event(
        self, order: Order, *, publish_to_branch: bool = True
    ):
        """
        Emit tracking event for real-time subscription.

        Called when order status changes or delivery location updates.
        Also sends push notification to customer, and publishes the change to
        the branch (branchOrderUpdated) for the business app.

        `publish_to_branch=False` para los pings de ubicacion del chofer
        (updateDeliveryLocation, cada ~10 s por pedido activo): no hay cambio
        de estado ni de pago, asi que no se reenvia el pedido entero por
        `branch_updates:{branchId}` ni se mandan pushes. El mapa en vivo de la
        app de negocios va por `delivery_location:{orderId}`
        (deliveryLocationUpdated).
        """
        if publish_to_branch:
            await self._publish_branch_order_event(order)
        try:
            # Import here to avoid circular dependency
            from schema.orders.subscriptions import publish_order_tracking
            from schema.orders.types import (
                CoordinatesType,
                OrderStatusEnum,
                OrderTrackingStreamPayload,
            )

            # Get delivery person location if assigned
            delivery_person_location = None
            distance_km = None
            estimated_minutes = None

            if order.deliveryPersonId:
                delivery_person = await self.delivery_repo.get_by_id(
                    order.deliveryPersonId
                )
                if delivery_person and delivery_person.currentLocation:
                    delivery_person_location = CoordinatesType(
                        type="Point",
                        coordinates=[
                            delivery_person.currentLocation.coordinates[0],
                            delivery_person.currentLocation.coordinates[1],
                        ],
                    )

                    # Calculate distance and ETA
                    from services.orders.utils import haversine_distance

                    distance_km = haversine_distance(
                        (
                            delivery_person.currentLocation.coordinates[0],
                            delivery_person.currentLocation.coordinates[1],
                        ),
                        tuple(
                            self._resolve_order_destination_coords(
                                order,
                                branch_coords=order.pickupAddress.coordinates.coordinates
                                if order.pickupAddress
                                else None,
                            )
                        ),
                    )
                    # Estimate 25 km/h average speed
                    estimated_minutes = int((distance_km / 25) * 60)

            # Calculate estimated minutes remaining from estimatedDeliveryTime
            estimated_minutes_remaining = None
            if order.estimatedDeliveryTime:
                remaining = (
                    order.estimatedDeliveryTime - datetime.utcnow()
                ).total_seconds() / 60
                estimated_minutes_remaining = max(0, int(remaining))

            # Create tracking payload
            tracking_payload = OrderTrackingStreamPayload(
                order_id=str(order.id),
                order_status=OrderStatusEnum(order.status.value),
                estimated_minutes_remaining=estimated_minutes_remaining,
                estimatedMinutes=estimated_minutes,
                distanceKm=round(distance_km, 2) if distance_km else None,
                deliveryPersonLocation=delivery_person_location,
            )

            # Publish to subscribers
            await publish_order_tracking(str(order.id), tracking_payload)

            print(
                f"[ORDER SERVICE] Emitted tracking event for order {order.id}, status: {order.status.value}"
            )

            # Send push notifications. Los pings de ubicación (publish_to_branch=False)
            # no son un cambio de estado: antes cada uno (cada ~10 s por pedido en
            # camino) le repetía al cliente la push "Tu pedido está en camino".
            if publish_to_branch:
                await self._send_order_status_notification(order)  # To customer
                await self._send_order_status_update_to_business(order)  # To business

        except Exception as e:
            # Don't fail the main operation if tracking event fails
            print(f"[ORDER SERVICE] Failed to emit tracking event: {e}")
            import traceback

            traceback.print_exc()

    async def _send_order_status_notification(self, order: Order):
        """Send push notification to customer about order status change."""
        try:
            from repositories.device_token_repository import (
                AUDIENCE_CUSTOMER,
                device_token_repo,
            )
            from services.push_notification_service import push_service

            # Get customer's device tokens
            device_tokens = await device_token_repo.get_by_user_id(
                str(order.customerId), audience=AUDIENCE_CUSTOMER
            )

            if not device_tokens:
                print(f"[PUSH] No device tokens for customer {order.customerId}")
                return

            # Status-specific messages
            status_messages = {
                OrderStatus.ACCEPTED: {
                    "title": "Pedido aceptado",
                    "body": f"Tu pedido #{order.orderNumber} ha sido aceptado y se esta preparando",
                },
                OrderStatus.PENDING_PAYMENT: {
                    "title": "Mensajero confirmado",
                    "body": f"Tu pedido #{order.orderNumber} ya puede pagarse",
                },
                OrderStatus.PREPARING: {
                    "title": "Preparando tu pedido",
                    "body": f"Estamos preparando tu pedido #{order.orderNumber}",
                },
                OrderStatus.READY_FOR_PICKUP: {
                    "title": "Pedido listo",
                    "body": f"Tu pedido #{order.orderNumber} esta listo para ser recogido",
                },
                OrderStatus.ON_THE_WAY: {
                    "title": "En camino",
                    "body": f"Tu pedido #{order.orderNumber} esta en camino",
                },
                OrderStatus.DELIVERED: {
                    "title": "Pedido entregado",
                    "body": f"Tu pedido #{order.orderNumber} ha sido entregado. Disfrutalo",
                },
                OrderStatus.CANCELLED: {
                    "title": "Pedido cancelado",
                    "body": f"Tu pedido #{order.orderNumber} ha sido cancelado",
                },
                OrderStatus.MODIFIED_BY_STORE: {
                    "title": "Pedido modificado",
                    "body": f"La tienda modifico tu pedido #{order.orderNumber}. Por favor revisalo",
                },
                OrderStatus.REJECTED_BY_STORE: {
                    "title": "Pedido rechazado",
                    "body": f"La tienda rechazo tu pedido #{order.orderNumber}. Puedes editarlo y reenviarlo",
                },
            }

            notification = status_messages.get(order.status)
            if not notification:
                return

            # Group tokens by platform
            ios_tokens = [t.token for t in device_tokens if t.platform == "IOS"]
            android_tokens = [t.token for t in device_tokens if t.platform == "ANDROID"]

            # Additional data payload
            data = {
                "orderId": str(order.id),
                "orderNumber": order.orderNumber,
                "status": order.status.value,
                "type": "order_status_update",
            }

            # Send to iOS devices
            if ios_tokens:
                await push_service.send_to_all(
                    tokens=ios_tokens,
                    title=notification["title"],
                    body=notification["body"],
                    data=data,
                    platform="IOS",
                )
                print(f"[PUSH] Sent to {len(ios_tokens)} iOS devices")

            # Send to Android devices
            if android_tokens:
                await push_service.send_to_all(
                    tokens=android_tokens,
                    title=notification["title"],
                    body=notification["body"],
                    data=data,
                    platform="ANDROID",
                )
                print(f"[PUSH] Sent to {len(android_tokens)} Android devices")

        except Exception as e:
            # Don't fail the main operation if push notification fails
            print(f"[PUSH] Failed to send notification: {e}")
            import traceback

            traceback.print_exc()

    async def _send_new_order_notification_to_business(
        self, order: Order, branch, business
    ):
        """Send push notification to business managers/owner when new order arrives."""
        try:
            from repositories.device_token_repository import (
                AUDIENCE_BUSINESS,
                BUSINESS_IOS_BUNDLE_ID,
                device_token_repo,
            )
            from services.push_notification_service import push_service

            # Collect user IDs to notify (owner + managers)
            user_ids_to_notify = [str(business.ownerId)]
            if hasattr(branch, "managerIds") and branch.managerIds:
                user_ids_to_notify.extend([str(mid) for mid in branch.managerIds])

            # Remove duplicates
            user_ids_to_notify = list(set(user_ids_to_notify))

            # Get device tokens for all managers/owner
            all_tokens = []
            for user_id in user_ids_to_notify:
                tokens = await device_token_repo.get_by_user_id(
                    user_id, audience=AUDIENCE_BUSINESS
                )
                all_tokens.extend(tokens)

            if not all_tokens:
                print(
                    f"[PUSH] No device tokens for business {business.id} managers/owner"
                )
                return

            # Notification message
            title = "Nuevo pedido"
            body = f"Pedido #{order.orderNumber} - ${order.total:.2f} - {len(order.items)} items"

            # Additional data payload
            data = {
                "orderId": str(order.id),
                "orderNumber": order.orderNumber,
                "branchId": str(order.branchId),
                "total": str(order.total),
                "status": order.status.value,
                "type": "new_order",
            }

            # Group tokens by platform
            ios_tokens = [t.token for t in all_tokens if t.platform == "IOS"]
            android_tokens = [t.token for t in all_tokens if t.platform == "ANDROID"]

            # Send to iOS devices
            if ios_tokens:
                await push_service.send_to_all(
                    tokens=ios_tokens,
                    title=title,
                    body=body,
                    data=data,
                    platform="IOS",
                    bundle_id=BUSINESS_IOS_BUNDLE_ID,
                )
                print(
                    f"[PUSH BUSINESS] New order sent to {len(ios_tokens)} iOS devices"
                )

            # Send to Android devices
            if android_tokens:
                await push_service.send_to_all(
                    tokens=android_tokens,
                    title=title,
                    body=body,
                    data=data,
                    platform="ANDROID",
                )
                print(
                    f"[PUSH BUSINESS] New order sent to {len(android_tokens)} Android devices"
                )

        except Exception as e:
            print(f"[PUSH BUSINESS] Failed to send new order notification: {e}")
            import traceback

            traceback.print_exc()

    async def _send_order_status_update_to_business(self, order: Order):
        """Send push notification to business managers/owner about order status updates."""
        try:
            from repositories.device_token_repository import (
                AUDIENCE_BUSINESS,
                BUSINESS_IOS_BUNDLE_ID,
                device_token_repo,
            )
            from services.push_notification_service import push_service

            # Only notify business for specific status changes
            business_relevant_statuses = [
                OrderStatus.CANCELLED,  # Customer cancelled
                OrderStatus.DELIVERED,  # Delivery confirmed
            ]

            if order.status not in business_relevant_statuses:
                return

            # Get branch and business
            branch = await branches_repo.get_by_id(order.branchId)
            business = await businesses_repo.get_by_id(order.businessId)

            if not branch or not business:
                return

            # Collect user IDs to notify
            user_ids_to_notify = [str(business.ownerId)]
            if hasattr(branch, "managerIds") and branch.managerIds:
                user_ids_to_notify.extend([str(mid) for mid in branch.managerIds])

            user_ids_to_notify = list(set(user_ids_to_notify))

            # Get device tokens
            all_tokens = []
            for user_id in user_ids_to_notify:
                tokens = await device_token_repo.get_by_user_id(
                    user_id, audience=AUDIENCE_BUSINESS
                )
                all_tokens.extend(tokens)

            if not all_tokens:
                return

            # Status-specific messages for business
            status_messages = {
                OrderStatus.CANCELLED: {
                    "title": "Pedido cancelado",
                    "body": f"Pedido #{order.orderNumber} ha sido cancelado",
                },
                OrderStatus.DELIVERED: {
                    "title": "Pedido entregado",
                    "body": f"Pedido #{order.orderNumber} fue entregado exitosamente",
                },
            }

            notification = status_messages.get(order.status)
            if not notification:
                return

            # Additional data payload
            data = {
                "orderId": str(order.id),
                "orderNumber": order.orderNumber,
                "branchId": str(order.branchId),
                "status": order.status.value,
                "type": "order_status_update_business",
            }

            # Group tokens by platform
            ios_tokens = [t.token for t in all_tokens if t.platform == "IOS"]
            android_tokens = [t.token for t in all_tokens if t.platform == "ANDROID"]

            # Send to iOS devices
            if ios_tokens:
                await push_service.send_to_all(
                    tokens=ios_tokens,
                    title=notification["title"],
                    body=notification["body"],
                    data=data,
                    platform="IOS",
                    bundle_id=BUSINESS_IOS_BUNDLE_ID,
                )
                print(
                    f"[PUSH BUSINESS] Status update sent to {len(ios_tokens)} iOS devices"
                )

            # Send to Android devices
            if android_tokens:
                await push_service.send_to_all(
                    tokens=android_tokens,
                    title=notification["title"],
                    body=notification["body"],
                    data=data,
                    platform="ANDROID",
                )
                print(
                    f"[PUSH BUSINESS] Status update sent to {len(android_tokens)} Android devices"
                )

        except Exception as e:
            print(f"[PUSH BUSINESS] Failed to send status update: {e}")
            import traceback

            traceback.print_exc()

    async def _notify_couriers(
        self,
        before: Optional[Order],
        updated: Order,
        actor: Optional[OrderActor],
        released_by_delivery_person_id: Optional[str] = None,
    ) -> None:
        """Pushes a AppMensajeros (services/couriers/courier_push.py). Nunca lanza ni
        frena la operación: el aviso masivo de "nuevo pedido" va en segundo plano."""
        try:
            from services.couriers.courier_push import notify_status_change

            await notify_status_change(
                before,
                updated,
                actor,
                released_by_delivery_person_id=released_by_delivery_person_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "No se pudo avisar a los choferes del pedido %s: %s",
                getattr(updated, "id", "?"),
                exc,
            )

    async def _notify_courier_unassigned(
        self, before: Order, updated: Order, reason: str
    ) -> None:
        """Avisa al chofer al que se le quitó el pedido sin pasar por update_status
        (update_items / resubmit_order ponen deliveryPersonId a None): sin esto
        seguiría yendo a recoger un pedido que ya no es suyo. Nunca lanza."""
        if not before.deliveryPersonId or updated.deliveryPersonId:
            return
        await self._release_courier_tracking(str(updated.id), str(before.deliveryPersonId))
        try:
            from services.couriers.courier_push import notify_courier_unassigned

            await notify_courier_unassigned(updated, str(before.deliveryPersonId), reason)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "No se pudo avisar al chofer del pedido %s: %s",
                getattr(updated, "id", "?"),
                exc,
            )
