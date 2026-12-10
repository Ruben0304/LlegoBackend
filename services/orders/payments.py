"""Estado de pago del pedido: métodos, efectivo y marcas de pago."""

import logging
import re
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Optional
from domain.orders import (
    Order,
    OrderActor,
    OrderStatus,
    OrderTimeline,
    PaymentStatus,
)
from repositories import (
    payment_methods_repo,
)
from repositories.payments_attempt_repository import payment_attempts_repo
from services.payments.enabled_methods import ENABLED_PAYMENT_METHOD_TYPES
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


class OrderPaymentsMixin:
    """Estado de pago del pedido: métodos, efectivo y marcas de pago."""

    async def _money_claimed_reason(self, order: Order) -> Optional[str]:
        """Motivo si el pedido tiene dinero pagado o declarado como enviado.

        Un pedido asi nunca debe cancelarse ni rehacerse automaticamente: el
        cliente ya puso (o dice haber puesto) su dinero.
        """
        if order.paymentStatus == PaymentStatus.COMPLETED:
            return "El pedido ya esta pagado"
        if order.status == OrderStatus.PAYMENT_IN_PROGRESS:
            return "El cliente ya envio el pago y esta pendiente de confirmacion"
        for attempt in await payment_attempts_repo.get_by_order_id(str(order.id)):
            status = getattr(attempt.status, "value", attempt.status)
            if status in self.MONEY_CLAIMED_ATTEMPT_STATUSES:
                return "El pedido tiene un pago enviado o en revision"
        return None

    async def _payment_started_reason(self, order: Order) -> Optional[str]:
        """Motivo si el cliente ya empezo a pagar (aunque no haya confirmado).

        Mientras el pago esta en curso no se puede cambiar el monto del pedido ni
        devolverlo a estados anteriores: el cliente podria estar transfiriendo
        el monto que ve en pantalla.
        """
        reason = await self._money_claimed_reason(order)
        if reason:
            return reason
        if await payment_attempts_repo.get_active_by_order_id(str(order.id)):
            return "El cliente ya inicio el pago de este pedido"
        return None

    @staticmethod
    def _normalize_payment_token(value: Any) -> str:
        token = unicodedata.normalize("NFKD", str(value or ""))
        token = "".join(ch for ch in token if not unicodedata.combining(ch))
        token = re.sub(r"[^a-zA-Z0-9]+", "", token).lower()
        return token

    async def _is_cash_payment_method(self, payment_method: str) -> bool:
        """
        Resolve cash-vs-prepaid using payment method code/method metadata when available.

        Fallback is conservative: unknown methods are treated as non-cash.
        """
        normalized = self._normalize_payment_token(payment_method)
        if not normalized:
            return False

        if normalized in self._payment_cash_cache:
            return self._payment_cash_cache[normalized]

        if normalized in self.CASH_PAYMENT_METHODS:
            self._payment_cash_cache[normalized] = True
            return True
        if normalized in self.NON_CASH_PAYMENT_METHODS:
            self._payment_cash_cache[normalized] = False
            return False

        payment_method_doc = await payment_methods_repo.get_by_code(payment_method)
        if payment_method_doc:
            method_token = self._normalize_payment_token(
                getattr(payment_method_doc, "method", "")
            )
            code_token = self._normalize_payment_token(
                getattr(payment_method_doc, "code", "")
            )
            name_token = self._normalize_payment_token(
                getattr(payment_method_doc, "name", "")
            )

            is_cash = (
                method_token in self.CASH_PAYMENT_METHODS
                or code_token in self.CASH_PAYMENT_METHODS
                or "efectivo" in name_token
                or "cash" in name_token
            )
            if not is_cash and (
                method_token in self.NON_CASH_PAYMENT_METHODS
                or code_token in self.NON_CASH_PAYMENT_METHODS
            ):
                self._payment_cash_cache[normalized] = False
                return False

            self._payment_cash_cache[normalized] = is_cash
            return is_cash

        self._payment_cash_cache[normalized] = False
        return False

    async def _resolve_payment_method(
        self, payment_method: str
    ) -> tuple[str, Optional[str], Optional[Any]]:
        payment_method_raw = str(payment_method or "").strip()
        if not payment_method_raw:
            raise ValueError("paymentMethod es requerido")

        payment_method_doc = None
        if len(payment_method_raw) == 24:
            payment_method_doc = await payment_methods_repo.get_by_id(
                payment_method_raw
            )
        if not payment_method_doc:
            payment_method_doc = await payment_methods_repo.get_by_code(
                payment_method_raw
            )

        if payment_method_doc:
            return (
                payment_method_doc.code,
                self._normalize_currency(payment_method_doc.currency, fallback="USD"),
                payment_method_doc,
            )

        # Legacy fallback: un código conocido aunque no esté en la base (apps antiguas).
        # Cualquier otro se rechaza: antes un pedido con paymentMethod "bitcoin" se creaba.
        if payment_method_raw.lower() in (
            self.CASH_PAYMENT_METHODS | self.NON_CASH_PAYMENT_METHODS
        ):
            return payment_method_raw, None, None
        raise ValueError("Método de pago no válido")

    def _payment_method_enabled(self, code: str, doc: Optional[Any]) -> bool:
        if doc is not None:
            return str(doc.method or "").lower() in ENABLED_PAYMENT_METHOD_TYPES
        # Código legado sin documento en la base: solo efectivo y transferencias.
        return code.lower() in self.CASH_PAYMENT_METHODS | {
            "transfer", "transferencia", "transfermovil", "banktransfer",
        }

    async def mark_payment_sent(self, order_id: str) -> Order:
        """El cliente declaro que envio la transferencia: PENDING_PAYMENT ->
        PAYMENT_IN_PROGRESS. A partir de aqui el pedido no se cancela solo."""
        return await self.update_status(
            order_id,
            OrderStatus.PAYMENT_IN_PROGRESS,
            OrderActor.CUSTOMER,
            "El cliente indico que envio el pago. Esperando confirmacion del negocio",
        )

    async def extend_payment_deadline(self, order_id: str) -> None:
        """El cliente pulso "Pagar": le damos un plazo fresco para transferir."""
        updated = await self.orders_repo.extend_deadline(
            order_id,
            datetime.utcnow() + timedelta(minutes=self.PAYMENT_START_GRACE_MINUTES),
            expected_status=OrderStatus.PENDING_PAYMENT,
        )
        # La tienda ve que el cliente empezo a pagar (ya no puede modificar el
        # pedido) y el plazo nuevo de la cuenta atras.
        await self._publish_branch_order_event(updated)

    async def mark_order_paid(self, order_id: str, attempt_id: str, *, session=None, notify=True) -> Optional[Order]:
        """Registra un pago completado y, si el pedido lo estaba esperando, lo pasa
        a ACCEPTED con un plazo nuevo para que el negocio empiece a preparar.

        Si el pago llega cuando el pedido ya no lo esperaba (p. ej. cancelado),
        NO se revive el pedido: se registra el pago y se marca para reembolso.
        """
        now = datetime.utcnow()
        # scheduledFor no cambia nunca tras crear el pedido: se lee antes para
        # que el plazo de ACCEPTED respete la hora de un pedido programado.
        options = {"session": session} if session is not None else {}
        current = await self.orders_repo.get_by_id(order_id, **options)
        scheduled_for = getattr(current, "scheduledFor", None) if current else None
        paid_order = await self.orders_repo.mark_paid(
            order_id,
            attempt_id,
            from_statuses=[OrderStatus.PENDING_PAYMENT, OrderStatus.PAYMENT_IN_PROGRESS],
            new_status=OrderStatus.ACCEPTED,
            timeline_entry=OrderTimeline(
                status=OrderStatus.ACCEPTED,
                timestamp=now,
                message="Pago confirmado. El negocio puede iniciar la elaboracion",
                actor=OrderActor.SYSTEM,
            ),
            deadline_at=self._next_deadline_for_status(
                OrderStatus.ACCEPTED, now, scheduled_for
            ),
            **options,
        )
        if paid_order:
            if notify:
                await self._emit_tracking_event(paid_order)
                await self._notify_couriers(current, paid_order, OrderActor.SYSTEM)
            return paid_order

        order = await self.orders_repo.get_by_id(order_id, **options)
        if not order:
            return None

        # Reintento del mismo pago sobre un pedido que ya avanzo: idempotente.
        if order.paymentStatus == PaymentStatus.COMPLETED and self._ids_equal(
            order.paymentId, attempt_id
        ):
            return order

        # Pedido aceptado que aun no tenia el pago registrado (flujos legados):
        # es justo el pago que esperaba, no hay nada que revisar.
        if (
            order.status == OrderStatus.ACCEPTED
            and order.paymentStatus != PaymentStatus.COMPLETED
        ):
            recorded = await self.orders_repo.record_payment(order_id, attempt_id, **options)
            if notify:
                await self._publish_branch_order_event(recorded)
            return recorded

        recorded = await self.orders_repo.record_payment(
            order_id,
            attempt_id,
            attention_reason=(
                f"Pago confirmado con el pedido en estado '{order.status.value}'. "
                "Revisar: posible reembolso o pago duplicado."
            ),
            timeline_entry=OrderTimeline(
                status=order.status,
                timestamp=now,
                message="Se recibio un pago fuera de tiempo. Soporte revisara el caso",
                actor=OrderActor.SYSTEM,
            ),
            **options,
        )
        if notify:
            await self._publish_branch_order_event(recorded)
        return recorded

    async def _settle_payments_on_cancel(self, order: Order) -> Order:
        """Al cancelar: anula los intentos de pago sin dinero y marca el pedido
        para reembolso/revision si el cliente ya pago o dice haber pagado."""
        await payment_attempts_repo.cancel_open_attempts_for_order(str(order.id))
        reason = await self._money_claimed_reason(order)
        if not reason:
            return order
        flagged = await self.orders_repo.mark_requires_attention(
            str(order.id),
            f"Pedido cancelado con dinero de por medio ({reason}). "
            "Revisar y reembolsar al cliente.",
        )
        return flagged or order
