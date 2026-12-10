"""Tope de cantidades (#58): 50 por ítem y 200 por pedido."""

import pytest

import services.orders.snapshots as snapshots_mod
import services.orders_service as mod
from services.orders_service import MAX_ITEM_QUANTITY, MAX_ORDER_QUANTITY, OrderValidationError

pytestmark = pytest.mark.asyncio

servicio = mod.order_service


async def test_cantidad_por_item_sobre_el_tope_se_rechaza():
    with pytest.raises(OrderValidationError) as exc:
        await servicio._build_order_item_snapshot(
            {"productId": "p1", "quantity": 1_000_000_000}, "b1", "USD", None
        )
    assert exc.value.code == "QUANTITY_LIMIT_EXCEEDED"
    assert str(MAX_ITEM_QUANTITY) in str(exc.value)


async def test_cantidad_cero_sigue_rechazada_con_su_mensaje():
    with pytest.raises(ValueError, match="mayor que 0"):
        await servicio._build_order_item_snapshot({"productId": "p1", "quantity": 0}, "b1", "USD", None)


async def test_item_en_el_tope_pasa_la_validacion_de_cantidad(monkeypatch):
    # En el tope llega a buscar el producto (que no existe): el error ya no es de cantidad.
    async def sin_producto(_id):
        return None

    monkeypatch.setattr(snapshots_mod, "products_repo", type("R", (), {"get_by_id": staticmethod(sin_producto)}))
    with pytest.raises(ValueError, match="no encontrado"):
        await servicio._build_order_item_snapshot(
            {"productId": "p1", "quantity": MAX_ITEM_QUANTITY}, "b1", "USD", None
        )


async def test_total_del_pedido_en_el_tope_pasa():
    servicio._assert_order_quantity_limit([{"quantity": 50}] * 4)
    assert MAX_ORDER_QUANTITY == 200


async def test_total_del_pedido_sobre_el_tope_se_rechaza():
    with pytest.raises(OrderValidationError) as exc:
        servicio._assert_order_quantity_limit([{"quantity": 50}] * 4 + [{"quantity": 1}])
    assert exc.value.code == "QUANTITY_LIMIT_EXCEEDED"
    assert str(MAX_ORDER_QUANTITY) in str(exc.value)
