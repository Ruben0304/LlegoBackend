"""Modificación y reenvío de pedidos."""

import logging
from datetime import datetime
from typing import List, Optional
from core.config import settings
from domain.orders import (
    Order,
    OrderActor,
    OrderItem,
    OrderStatus,
    OrderTimeline,
)
from repositories import (
    branches_repo,
)
from services.access.access_checker import access_checker
from services.couriers.courier_push import UNASSIGNED_MODIFIED_BY_STORE, UNASSIGNED_RESUBMITTED
from utils.dinero import cargo_de_servicio, sumar, total_pedido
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


class OrderModificationsMixin:
    """Modificación y reenvío de pedidos."""

    async def modify_order_items(
        self, order_id: str, new_items: List[dict], reason: str, user_id: str
    ) -> Order:
        """Modify order items (business action for out of stock, etc.)."""
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        if order.status not in [
            OrderStatus.PENDING_ACCEPTANCE,
            OrderStatus.AWAITING_DELIVERY_ACCEPTANCE,
            OrderStatus.PENDING_PAYMENT,
            OrderStatus.ACCEPTED,
        ]:
            raise ValueError("No se puede modificar el pedido en este estado")

        # Verify user has access to the branch
        has_access, error_msg = await access_checker.check_branch_access(
            user_id, order.branchId
        )
        if not has_access:
            raise ValueError(error_msg or "No autorizado para modificar este pedido")

        # Modificar reinicia el ciclo del pedido y olvida el intento de pago: si
        # el cliente ya pago (o esta pagando) eso termina en cobro doble o en un
        # pedido cancelado sin reembolso.
        payment_reason = await self._payment_started_reason(order)
        if payment_reason:
            raise ValueError(
                f"No se puede modificar: {payment_reason}. "
                "Comunicate con el cliente por el chat del pedido."
            )

        branch = await branches_repo.get_by_id(order.branchId)
        if not branch:
            raise ValueError("Sucursal no encontrada")
        exchange_rate = self._resolve_order_exchange_rate(order, branch)
        order_currency = self._normalize_currency(order.currency, fallback="USD")

        # Build new items list with snapshots
        self._assert_order_quantity_limit(new_items)
        modified_items: List[OrderItem] = []
        line_subtotals: List[float] = []

        for item in new_items:
            order_item, line_subtotal = await self._build_order_item_snapshot(
                item=item,
                branch_id=str(order.branchId),
                order_currency=order_currency,
                exchange_rate=exchange_rate,
            )

            # Check if this item was modified
            original_item = next(
                (
                    i
                    for i in order.items
                    if i.itemType == order_item.itemType
                    and self._ids_equal(i.itemId, order_item.itemId)
                    and (i.requestDescription or "")
                    == (order_item.requestDescription or "")
                ),
                None,
            )
            was_modified = (
                original_item is None
                or original_item.quantity != order_item.quantity
                or original_item.finalPrice != order_item.finalPrice
                or original_item.name != order_item.name
                or (original_item.comboSelections or [])
                != (order_item.comboSelections or [])
                or bool(getattr(original_item, "hasGift", False))
                != bool(order_item.hasGift)
            )

            order_item.wasModifiedByStore = was_modified
            modified_items.append(order_item)
            line_subtotals.append(line_subtotal)

        # Recalculate total (service charge recalculated on new subtotal)
        subtotal = sumar(line_subtotals)
        total_discounts = sumar(d.amount for d in order.discounts)
        service_charge = cargo_de_servicio(subtotal, settings.service_fee_rate)
        total = total_pedido(subtotal, order.deliveryFee, service_charge, total_discounts)

        timeline_entry = OrderTimeline(
            status=OrderStatus.MODIFIED_BY_STORE,
            timestamp=datetime.utcnow(),
            message=f"Pedido modificado: {reason}",
            actor=OrderActor.BUSINESS,
        )

        updated_order = await self.orders_repo.update_items(
            order_id, modified_items, subtotal, service_charge, total, timeline_entry
        )

        if not updated_order:
            raise ValueError("Error al modificar el pedido")

        # TODO: Send push notification to customer

        # Emit tracking event for real-time subscription
        await self._emit_tracking_event(updated_order)
        # update_items le quita el chofer al pedido: que lo sepa.
        await self._notify_courier_unassigned(
            order, updated_order, UNASSIGNED_MODIFIED_BY_STORE
        )

        return updated_order

    async def accept_modifications(self, order_id: str, user_id: str) -> Order:
        """Accept store modifications and resubmit for branch confirmation."""
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        if not self._ids_equal(order.customerId, user_id):
            raise ValueError("No autorizado")

        if order.status != OrderStatus.MODIFIED_BY_STORE:
            raise ValueError("El pedido no tiene modificaciones pendientes")

        return await self.resubmit_order(
            order_id,
            user_id,
            comment="Cliente acepto modificaciones y reenvio el pedido",
        )

    async def reject_modifications(self, order_id: str, user_id: str) -> Order:
        """Reject store modifications and cancel order (customer action)."""
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        if not self._ids_equal(order.customerId, user_id):
            raise ValueError("No autorizado")

        if order.status != OrderStatus.MODIFIED_BY_STORE:
            raise ValueError("El pedido no tiene modificaciones pendientes")

        return await self.update_status(
            order_id,
            OrderStatus.CANCELLED,
            OrderActor.CUSTOMER,
            "Cliente rechazo modificaciones y abandono el pedido",
        )

    async def resubmit_order(
        self,
        order_id: str,
        user_id: str,
        new_items: Optional[List[dict]] = None,
        comment: Optional[str] = None,
    ) -> Order:
        """Customer resubmits the order to the initial review state."""
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        if not self._ids_equal(order.customerId, user_id):
            raise ValueError("No autorizado")

        allowed_statuses = {
            OrderStatus.MODIFIED_BY_STORE,
            OrderStatus.REJECTED_BY_STORE,
            OrderStatus.AWAITING_DELIVERY_ACCEPTANCE,
            OrderStatus.PENDING_PAYMENT,
        }
        if order.status not in allowed_statuses:
            raise ValueError("El pedido no puede reenviarse en este estado")

        # Reenviar borra el intento de pago del pedido: con un pago en curso eso
        # deja la transferencia huerfana y obliga a pagar de nuevo.
        payment_reason = await self._payment_started_reason(order)
        if payment_reason:
            raise ValueError(f"No se puede reenviar el pedido: {payment_reason}")

        branch = await branches_repo.get_by_id(order.branchId)
        if not branch:
            raise ValueError("Sucursal no encontrada")
        exchange_rate = self._resolve_order_exchange_rate(order, branch)
        order_currency = self._normalize_currency(order.currency, fallback="USD")

        updated_items: Optional[List[OrderItem]] = None
        subtotal_value: Optional[float] = None
        service_charge_value: Optional[float] = None
        total_value: Optional[float] = None

        if new_items is not None:
            self._assert_order_quantity_limit(new_items)
            rebuilt_items: List[OrderItem] = []
            line_subtotals: List[float] = []
            for item in new_items:
                order_item, line_subtotal = await self._build_order_item_snapshot(
                    item=item,
                    branch_id=str(order.branchId),
                    order_currency=order_currency,
                    exchange_rate=exchange_rate,
                )
                rebuilt_items.append(order_item)
                line_subtotals.append(line_subtotal)

            total_discounts = sumar(d.amount for d in order.discounts)
            subtotal_value = sumar(line_subtotals)
            service_charge_value = cargo_de_servicio(subtotal_value, settings.service_fee_rate)
            total_value = total_pedido(
                subtotal_value, order.deliveryFee, service_charge_value, total_discounts
            )
            updated_items = rebuilt_items

        timeline_message = (
            comment or ""
        ).strip() or "Cliente reenvio el pedido para una nueva revision de la tienda"
        timeline_entry = OrderTimeline(
            status=OrderStatus.PENDING_ACCEPTANCE,
            timestamp=datetime.utcnow(),
            message=timeline_message,
            actor=OrderActor.CUSTOMER,
        )

        updated_order = await self.orders_repo.resubmit_order(
            order_id,
            timeline_entry,
            items=updated_items,
            subtotal=subtotal_value,
            service_charge=service_charge_value,
            total=total_value,
        )
        if not updated_order:
            raise ValueError("No se pudo reenviar el pedido")

        await self._emit_tracking_event(updated_order)
        # resubmit_order le quita el chofer al pedido (p. ej. desde pendiente de pago).
        await self._notify_courier_unassigned(order, updated_order, UNASSIGNED_RESUBMITTED)
        return updated_order
