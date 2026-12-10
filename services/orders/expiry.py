"""Plazos y vencimiento de pedidos."""

import logging
from datetime import datetime, timedelta
from typing import Optional
from domain.orders import (
    Order,
    OrderActor,
    OrderStatus,
    OrderTimeline,
)
from services.orders.utils import (
    effective_order_deadline,
    scheduled_preparation_floor,
)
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


class OrderExpiryMixin:
    """Plazos y vencimiento de pedidos."""

    @classmethod
    def _next_deadline_for_status(
        cls,
        status: OrderStatus,
        now: Optional[datetime] = None,
        scheduled_for: Optional[datetime] = None,
    ) -> Optional[datetime]:
        """Plazo del estado contado desde `now`. Si el pedido es programado y el
        plazo exige empezar la elaboración, nunca antes de scheduledFor - 30 min."""
        minutes = cls.STATUS_TIMEOUT_MINUTES.get(status)
        if minutes is None:
            return None
        base = now or datetime.utcnow()
        return effective_order_deadline(
            status, base + timedelta(minutes=minutes), scheduled_for
        )

    @staticmethod
    def _timeout_cancel_message(status: OrderStatus) -> str:
        mapping = {
            OrderStatus.PENDING_ACCEPTANCE: (
                "Cancelado automaticamente: la tienda no respondio a tiempo"
            ),
            OrderStatus.MODIFIED_BY_STORE: (
                "Cancelado automaticamente: el cliente no reenvio el pedido modificado a tiempo"
            ),
            OrderStatus.REJECTED_BY_STORE: (
                "Cancelado automaticamente: el cliente no reenvio el pedido rechazado a tiempo"
            ),
            OrderStatus.AWAITING_DELIVERY_ACCEPTANCE: (
                "Cancelado automaticamente: ningun mensajero acepto a tiempo"
            ),
            OrderStatus.PENDING_PAYMENT: (
                "Cancelado automaticamente: el cliente no completo el pago a tiempo"
            ),
            OrderStatus.PAYMENT_IN_PROGRESS: (
                "Cancelado automaticamente: el pago no se confirmo a tiempo"
            ),
            OrderStatus.ACCEPTED: (
                "Cancelado automaticamente: la tienda no inicio la elaboracion a tiempo"
            ),
        }
        return mapping.get(status, "Cancelado automaticamente por expiracion")

    async def expire_stale_pre_preparation_orders(self, limit: int = 100) -> int:
        """Auto-cancel timed-out orders before PREPARING."""
        expired_orders = await self.orders_repo.get_expired_preparation_candidates(
            statuses=list(self.PRE_PREPARATION_TIMEOUT_STATUSES),
            now=datetime.utcnow(),
            limit=limit,
        )
        expired_count = 0
        for order in expired_orders:
            if await self.expire_order(order) == "cancelled":
                expired_count += 1
        return expired_count

    async def expire_order(self, order: Order) -> str:
        """Aplica el vencimiento de plazo a UN pedido ya vencido.

        Devuelve "cancelled", "escalated", "deferred" (pedido programado cuyo
        plazo real aún no llegó) o "skipped" (cambio de estado en paralelo).
        Lo usa el worker y el sandbox E2E para simular timeouts.
        """
        # Pedido programado: el plazo para empezar a elaborar no vence antes de
        # scheduledFor - 30 min, aunque el deadlineAt guardado sea anterior
        # (pedidos de antes de esta regla, o caminos que pasan a ACCEPTED sin
        # recalcular el plazo, como los webhooks de QvaPay/TronDealer). Se
        # corre el deadline a ese mínimo: el worker no lo vuelve a coger hasta
        # entonces y las apps ven el plazo real.
        floor = scheduled_preparation_floor(order.status, getattr(order, "scheduledFor", None))
        if floor is not None and floor > datetime.utcnow():
            await self.orders_repo.extend_deadline(
                str(order.id), floor, expected_status=order.status
            )
            return "deferred"

        try:
            # Con dinero de por medio no se cancela nunca: el cliente se
            # quedaria sin pedido y sin su dinero. Se escala a un admin.
            money_reason = await self._money_claimed_reason(order)
            if money_reason:
                await self._escalate_expired_order(order, money_reason)
                return "escalated"

            await self.update_status(
                str(order.id),
                OrderStatus.CANCELLED,
                OrderActor.SYSTEM,
                self._timeout_cancel_message(order.status),
                # Solo si sigue en el estado que se evaluo y su plazo sigue
                # vencido: si en paralelo la tienda acepto o el cliente pago /
                # empezo a pagar, no se cancela.
                expected_status=order.status,
                require_expired_deadline=True,
            )
            return "cancelled"
        except ValueError:
            # Race-safe: if status changed concurrently, skip it.
            return "skipped"

    async def _escalate_expired_order(self, order: Order, reason: str) -> None:
        """Deadline vencido en un pedido con dinero: se marca para seguimiento y
        se quita el deadline para que el worker no lo vuelva a procesar."""
        stage = {
            OrderStatus.PAYMENT_IN_PROGRESS: "el negocio no confirmo el pago a tiempo",
            OrderStatus.ACCEPTED: "el negocio no inicio la elaboracion a tiempo",
        }.get(order.status, f"el pedido no avanzo a tiempo ({order.status.value})")
        flagged = await self.orders_repo.mark_requires_attention(
            str(order.id),
            f"{reason}; {stage}",
            timeline_entry=OrderTimeline(
                status=order.status,
                timestamp=datetime.utcnow(),
                message="Tu pedido esta tardando mas de lo normal. Soporte ya fue avisado",
                actor=OrderActor.SYSTEM,
            ),
            expected_status=order.status,
            clear_deadline=True,
        )
        if flagged:
            print(
                f"[ORDER TIMEOUT] Pedido {order.id} escalado en vez de cancelado: "
                f"{flagged.attentionReason}"
            )
            await self._emit_tracking_event(flagged)
