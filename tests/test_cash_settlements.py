"""Al entregar un pedido en efectivo se anota UNA liquidación pendiente en cash_settlements (#63)."""

from datetime import datetime
from types import SimpleNamespace

import pytest
from bson import ObjectId
from orders_patch import patch_orders

import repositories.cash_settlement_repository as repo_mod
import services.orders.service as mod
from domain.orders import OrderStatus
from repositories.cash_settlement_repository import cash_settlements_repo

pytestmark = pytest.mark.asyncio


class ColeccionFalsa:
    """update_one con upsert por orderId, como el índice único + $setOnInsert."""

    def __init__(self):
        self.docs = {}

    async def update_one(self, filtro, cambio, upsert=False):
        clave = filtro["orderId"]
        nuevo = clave not in self.docs
        if nuevo:
            self.docs[clave] = dict(cambio["$setOnInsert"])
        return SimpleNamespace(upserted_id=clave if nuevo else None)


def _pedido(pago="cash"):
    return SimpleNamespace(
        id=ObjectId(), orderNumber="LL-1", customerId=ObjectId(), branchId=ObjectId(),
        businessId=ObjectId(), deliveryPersonId=ObjectId(), currency="USD", total=25.5,
        deliveryFee=3.0, serviceCharge=1.5, paymentMethod=pago, status=OrderStatus.ON_THE_WAY,
        deliveryVerificationCode="4821",
    )


@pytest.fixture
def coleccion(monkeypatch):
    col = ColeccionFalsa()
    monkeypatch.setattr(repo_mod, "get_database", lambda: {"cash_settlements": col})
    return col


@pytest.fixture
def servicio(monkeypatch):
    s = mod.order_service
    pedido = _pedido()
    s.pedido = pedido

    async def devolver(*_a, **_k):
        return pedido

    async def nada(*_a, **_k):
        return None

    async def codigo_ok(*_a, **_k):
        return None

    monkeypatch.setattr(s, "orders_repo", SimpleNamespace(get_by_id=devolver, update_payment_status=nada))
    async def repartidor(_u):
        return SimpleNamespace(id=pedido.deliveryPersonId)

    monkeypatch.setattr(s, "delivery_repo", SimpleNamespace(
        get_by_user_id=repartidor,
        complete_delivery=nada,
    ))
    monkeypatch.setattr(s, "update_status", devolver)
    monkeypatch.setattr(s, "_check_delivery_code", codigo_ok)
    return s


async def test_entrega_en_efectivo_crea_la_liquidacion(servicio, coleccion):
    await servicio.confirm_delivery(str(servicio.pedido.id), "u1", "4821")
    (doc,) = coleccion.docs.values()
    p = servicio.pedido
    assert doc["orderId"] == p.id and doc["orderNumber"] == "LL-1"
    assert doc["branchId"] == p.branchId and doc["businessId"] == p.businessId
    assert doc["customerId"] == p.customerId and doc["deliveryPersonId"] == p.deliveryPersonId
    assert (doc["currency"], doc["amountCollected"]) == ("USD", 25.5)
    assert (doc["deliveryFee"], doc["platformCommission"]) == (3.0, 1.5)
    assert doc["status"] == "pending" and isinstance(doc["createdAt"], datetime)


async def test_transferencia_no_crea_liquidacion(servicio, coleccion):
    servicio.pedido.paymentMethod = "transfermovil"
    await servicio.confirm_delivery(str(servicio.pedido.id), "u1", "4821")
    assert coleccion.docs == {}


async def test_doble_entrega_no_duplica(servicio, coleccion):
    await servicio.confirm_delivery(str(servicio.pedido.id), "u1", "4821")
    await servicio.confirm_delivery(str(servicio.pedido.id), "u1", "4821")
    assert len(coleccion.docs) == 1


async def test_recogida_en_tienda_en_efectivo_crea_liquidacion_sin_repartidor(servicio, coleccion, monkeypatch):
    p = servicio.pedido
    p.deliveryPersonId, p.deliveryMode, p.status = None, "pickup", OrderStatus.READY_FOR_PICKUP

    async def acceso(*_a, **_k):
        return None

    patch_orders(monkeypatch, "access_checker", SimpleNamespace(require_branch_access=acceso))
    await servicio.deliver_pickup_order(str(p.id), "u1", "4821")
    (doc,) = coleccion.docs.values()
    assert doc["deliveryPersonId"] is None


async def test_fallo_al_insertar_no_impide_la_entrega(servicio, monkeypatch, caplog):
    async def falla(*_a, **_k):
        raise RuntimeError("mongo caído")

    patch_orders(monkeypatch, "cash_settlements_repo", SimpleNamespace(create_for_order=falla))
    with caplog.at_level("ERROR"):
        entregado = await servicio.confirm_delivery(str(servicio.pedido.id), "u1", "4821")
    assert entregado is servicio.pedido
    assert str(servicio.pedido.id) in caplog.text


async def test_repo_create_for_order_es_idempotente(coleccion):
    p = _pedido()
    assert await cash_settlements_repo.create_for_order(p, p.deliveryPersonId) is True
    assert await cash_settlements_repo.create_for_order(p, p.deliveryPersonId) is False
