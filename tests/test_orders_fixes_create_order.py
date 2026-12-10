"""createOrder rechaza métodos de pago dormidos (#62) y códigos promocionales (#64)."""

from types import SimpleNamespace

import pytest
from orders_patch import patch_orders

import services.orders_service as mod
from services.orders_service import OrderValidationError

pytestmark = pytest.mark.asyncio


def _async(valor):
    async def _fn(*_a, **_k):
        return valor

    return _fn


def _crear(servicio, **kw):
    args = dict(
        customer_id="u1",
        branch_id="b1",
        items=[{"productId": "p1", "quantity": 1}],
        delivery_address=None,
        payment_method="wallet_usd",
        fulfillment_type="PICKUP",
        pickup_branch_id="b1",
    )
    args.update(kw)
    return servicio.create_order(**args)


@pytest.fixture
def servicio(monkeypatch):
    rama = SimpleNamespace(
        id="b1", businessId="biz1", isActive=True, catalogOnly=False, pickupEnabled=True,
        acceptingOrders=True, isDemoStore=False, schedule=None, acceptedCurrency="BOTH",
        paymentMethodIds=[],
    )
    patch_orders(monkeypatch, "branches_repo", SimpleNamespace(get_by_id=_async(rama)))
    monkeypatch.setattr("repositories.businesses_repo", SimpleNamespace(
        get_by_id=_async(SimpleNamespace(id="biz1", approvalStatus="approved"))
    ))
    s = mod.order_service
    monkeypatch.setattr(s, "_is_branch_open_for_pickup", lambda *_: True)
    s.rama = rama
    return s


def _metodo(monkeypatch, method):
    doc = SimpleNamespace(id="m1", code="x", method=method, currency="USD")
    patch_orders(monkeypatch, "payment_methods_repo", SimpleNamespace(
        get_by_id=_async(doc), get_by_code=_async(doc)
    ))


async def test_promo_code_se_rechaza(servicio):
    with pytest.raises(OrderValidationError) as exc:
        await _crear(servicio, promo_code="INEXISTENTE")
    assert exc.value.code == "PROMO_CODE_INVALID"


async def test_promo_code_vacio_no_se_rechaza(servicio, monkeypatch):
    _metodo(monkeypatch, "wallet")
    # Llega hasta el método de pago (que sí se rechaza): el promoCode vacío no molesta.
    with pytest.raises(OrderValidationError) as exc:
        await _crear(servicio, promo_code="  ")
    assert exc.value.code == "PAYMENT_METHOD_NOT_AVAILABLE"


@pytest.mark.parametrize("metodo", ["wallet", "stripe", "qvapay"])
async def test_metodo_dormido_se_rechaza(servicio, monkeypatch, metodo):
    _metodo(monkeypatch, metodo)
    with pytest.raises(OrderValidationError) as exc:
        await _crear(servicio)
    assert exc.value.code == "PAYMENT_METHOD_NOT_AVAILABLE"
    assert "no está disponible" in str(exc.value)


async def test_metodo_dormido_en_tienda_demo_sigue_su_camino(servicio, monkeypatch):
    _metodo(monkeypatch, "wallet")
    servicio.rama.isDemoStore = True
    with pytest.raises(Exception) as exc:
        await _crear(servicio)
    assert getattr(exc.value, "code", None) != "PAYMENT_METHOD_NOT_AVAILABLE"


@pytest.mark.parametrize("metodo", ["cash", "transfer"])
async def test_cash_y_transfer_pasan_la_validacion(servicio, monkeypatch, metodo):
    _metodo(monkeypatch, metodo)
    assert servicio._payment_method_enabled("x", SimpleNamespace(method=metodo))
    assert servicio._payment_method_enabled("efectivo", None)
    assert not servicio._payment_method_enabled("wallet", None)
