"""Moneda y tasa de cambio del pedido."""

import logging
from typing import Any, Optional
from utils.currency import normalize_currency

from services.orders.common import *  # noqa: F401,F403

logger = logging.getLogger(__name__)


class OrderCurrencyMixin:
    """Moneda y tasa de cambio del pedido."""

    @staticmethod
    def _normalize_currency(currency: Optional[str], fallback: str = "USD") -> str:
        return normalize_currency(currency, fallback=fallback)

    @staticmethod
    def _resolve_exchange_rate(branch: Any) -> Optional[float]:
        rate = getattr(branch, "exchangeRate", None)
        if rate is None:
            return None
        try:
            value = float(rate)
            return value if value > 0 else None
        except (TypeError, ValueError):
            return None

    @classmethod
    def _resolve_order_exchange_rate(cls, order: Any, branch: Any) -> Optional[float]:
        """Tasa a usar al recalcular un pedido existente (modificacion/reenvio).

        Prioriza la tasa que quedo congelada en el pedido al crearlo, para que
        un cambio posterior de `branch.exchangeRate` no altere retroactivamente
        el total de un pedido que el cliente ya acepto. Solo cae a la tasa
        actual de la sucursal para pedidos legados que no tienen snapshot.
        """
        frozen_rate = getattr(order, "exchangeRate", None)
        if frozen_rate is not None:
            try:
                value = float(frozen_rate)
                if value > 0:
                    return value
            except (TypeError, ValueError):
                pass
        return cls._resolve_exchange_rate(branch)

    def _convert_amount(
        self,
        amount: float,
        from_currency: str,
        to_currency: str,
        exchange_rate: Optional[float],
    ) -> float:
        value = float(amount or 0.0)
        from_curr = self._normalize_currency(from_currency, fallback="USD")
        to_curr = self._normalize_currency(to_currency, fallback="USD")

        if from_curr == to_curr:
            return value

        if not exchange_rate or exchange_rate <= 0:
            raise ValueError(
                "Falta exchangeRate valido en la sucursal para convertir monedas"
            )

        if from_curr == "USD" and to_curr == "CUP":
            return value * exchange_rate
        if from_curr == "CUP" and to_curr == "USD":
            return value / exchange_rate
        raise ValueError(f"Conversion de moneda no soportada: {from_curr} -> {to_curr}")

    def _resolve_order_currency(
        self, branch: Any, payment_method_currency: Optional[str]
    ) -> str:
        if payment_method_currency in {"USD", "CUP"}:
            return payment_method_currency

        accepted_currency = (getattr(branch, "acceptedCurrency", None) or "").upper()
        if accepted_currency in {"USD", "CUP"}:
            return accepted_currency
        if accepted_currency == "BOTH":
            return "USD"
        return "USD"
