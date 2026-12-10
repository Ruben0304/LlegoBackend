"""#23: guard de tracking del mensajero bajo concurrencia.

Una coleccion falsa aplica los filtros de verdad (igualdad y $in) y un gancho
simula la carrera: el pedido se desasigna/reasigna entre la lectura del servicio
y su escritura. Sin MongoDB real: la atomicidad del update condicional la da
MongoDB; aqui se prueba que el filtro lleva mensajero y estado.
"""

import asyncio
import json
import os
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import pytest
from bson import ObjectId

from domain.orders import OrderStatus
from repositories.orders_repository import DeliveryPersonRepository, OrderRepository
from services.orders.service import OrderService, OrderValidationError
from utils import rate_limit

ORDER_ID = str(ObjectId())
COURIER_ID = str(ObjectId())
OTHER_COURIER_ID = str(ObjectId())
USER_ID = str(ObjectId())


def run(coro):
    return asyncio.run(coro)


def _match(doc, filtro):
    for k, cond in filtro.items():
        if isinstance(cond, dict) and "$in" in cond:
            if doc.get(k) not in cond["$in"]:
                return False
        elif doc.get(k) != cond:
            return False
    return True


class FakeCollection:
    def __init__(self, *docs):
        self.docs = list(docs)

    def _find(self, filtro):
        return next((d for d in self.docs if _match(d, filtro)), None)

    async def find_one_and_update(self, filtro, update, return_document=None):
        doc = self._find(filtro)
        if doc is None:
            return None
        doc.update(update.get("$set", {}))
        doc.setdefault("timeline", []).extend([update["$push"]["timeline"]] if "$push" in update else [])
        return doc

    async def update_one(self, filtro, update):
        doc = self._find(filtro)
        changed = 0
        if doc is not None:
            before = dict(doc)
            doc.update(update.get("$set", {}))
            changed = int(doc != before)
        return SimpleNamespace(matched_count=int(doc is not None), modified_count=changed)


def _order_doc(status="on_the_way", courier=COURIER_ID):
    return {
        "_id": ObjectId(ORDER_ID),
        "status": status,
        "deliveryPersonId": ObjectId(courier) if courier else None,
    }


def _repo(monkeypatch, doc):
    repo = OrderRepository()
    col = FakeCollection(doc)
    monkeypatch.setattr(repo, "_get_collection", lambda: col)
    monkeypatch.setattr(OrderRepository, "_doc_to_order", staticmethod(lambda d: d))
    return repo, col


# --- repositorio ------------------------------------------------------------


def test_courier_holds_order(monkeypatch):
    repo, col = _repo(monkeypatch, _order_doc())
    assert run(repo.courier_holds_order(ORDER_ID, COURIER_ID)) is True
    assert run(repo.courier_holds_order(ORDER_ID, OTHER_COURIER_ID)) is False
    col.docs[0]["status"] = "delivered"
    assert run(repo.courier_holds_order(ORDER_ID, COURIER_ID)) is False
    col.docs[0].update(status="on_the_way", deliveryPersonId=None)
    assert run(repo.courier_holds_order(ORDER_ID, COURIER_ID)) is False
    assert col.docs[0]["deliveryPersonId"] is None  # el update no-op no reasigna


def test_update_status_exige_el_mensajero_esperado(monkeypatch):
    repo, col = _repo(monkeypatch, _order_doc(status="ready_for_pickup"))
    entrada = SimpleNamespace(model_dump=lambda: {})
    args = (ORDER_ID, OrderStatus.ON_THE_WAY, entrada)
    assert run(repo.update_status(*args, expected_delivery_person_id=OTHER_COURIER_ID)) is None
    assert col.docs[0]["status"] == "ready_for_pickup"
    assert run(repo.update_status(*args, expected_delivery_person_id=COURIER_ID)) is not None
    assert col.docs[0]["status"] == "on_the_way"


def test_clear_delivery_person_solo_si_sigue_siendo_el_mismo(monkeypatch):
    repo, col = _repo(monkeypatch, _order_doc(status="pending_payment"))
    assert run(repo.clear_delivery_person(ORDER_ID, expected_delivery_person_id=OTHER_COURIER_ID)) is None
    assert col.docs[0]["deliveryPersonId"] == ObjectId(COURIER_ID)
    assert run(repo.clear_delivery_person(ORDER_ID, expected_delivery_person_id=COURIER_ID)) is not None
    assert col.docs[0]["deliveryPersonId"] is None


def test_clear_current_order_solo_si_apunta_a_ese_pedido():
    repo = DeliveryPersonRepository()
    col = FakeCollection({"_id": ObjectId(COURIER_ID), "currentOrderId": ObjectId(ORDER_ID)})
    repo._get_collection = lambda: col
    assert run(repo.clear_current_order(COURIER_ID, str(ObjectId()))) is False
    assert col.docs[0]["currentOrderId"] == ObjectId(ORDER_ID)
    assert run(repo.clear_current_order(COURIER_ID, ORDER_ID)) is True
    assert col.docs[0]["currentOrderId"] is None


# --- servicio: carrera entre la lectura y la escritura ----------------------


def _servicio(monkeypatch, doc, status, race_on_read):
    """Servicio con el repo real sobre la coleccion falsa. En la lectura numero
    `race_on_read` (la ultima antes de escribir) el pedido pasa a OTHER_COURIER."""
    repo, col = _repo(monkeypatch, doc)
    lecturas = {"n": 0}

    async def get_by_id(_order_id, **_k):
        lecturas["n"] += 1
        d = col.docs[0]
        snap = SimpleNamespace(
            id=ORDER_ID,
            status=OrderStatus(d["status"]),
            deliveryPersonId=d["deliveryPersonId"],
            deliveryVerificationCode="123456",
            paymentMethod="cash",
            paymentStatus=None,
            scheduledFor=None,
            assignedAt=None,
        )
        if lecturas["n"] == race_on_read:
            d["deliveryPersonId"] = ObjectId(OTHER_COURIER_ID)
        return snap

    repo.get_by_id = get_by_id
    svc = OrderService()
    svc.orders_repo = repo
    courier = SimpleNamespace(id=COURIER_ID, currentOrderId=None)
    svc.delivery_repo = SimpleNamespace(
        get_by_user_id=AsyncMock(return_value=courier),
        assign_order=AsyncMock(),
        complete_delivery=AsyncMock(),
        clear_current_order=AsyncMock(),
    )
    svc._is_cash_payment_method = AsyncMock(return_value=True)
    svc._check_delivery_code = AsyncMock()
    svc._emit_tracking_event = AsyncMock()
    svc._notify_couriers = AsyncMock()
    svc._record_cash_settlement = AsyncMock()
    return svc, col


def test_confirm_pickup_desasignado_entre_lectura_y_escritura_no_pasa(monkeypatch):
    # lectura 1: confirm_pickup; lectura 2: update_status -> justo despues se reasigna
    svc, col = _servicio(monkeypatch, _order_doc(status="ready_for_pickup"), "ready_for_pickup", race_on_read=2)
    with pytest.raises(ValueError, match="cambio de estado"):
        run(svc.confirm_pickup(ORDER_ID, USER_ID))
    assert col.docs[0]["status"] == "ready_for_pickup"
    assert col.docs[0]["deliveryPersonId"] == ObjectId(OTHER_COURIER_ID)
    svc.delivery_repo.assign_order.assert_not_awaited()


def test_confirm_pickup_sin_carrera_pasa_y_fija_el_pedido(monkeypatch):
    svc, col = _servicio(monkeypatch, _order_doc(status="ready_for_pickup"), "ready_for_pickup", race_on_read=99)
    run(svc.confirm_pickup(ORDER_ID, USER_ID))
    assert col.docs[0]["status"] == "on_the_way"
    svc.delivery_repo.assign_order.assert_awaited_once_with(COURIER_ID, ORDER_ID)


def test_confirm_delivery_reasignado_no_entrega_ni_cobra_ni_libera(monkeypatch):
    svc, col = _servicio(monkeypatch, _order_doc(), "on_the_way", race_on_read=2)
    with pytest.raises(ValueError, match="cambio de estado"):
        run(svc.confirm_delivery(ORDER_ID, USER_ID, "123456"))
    assert col.docs[0]["status"] == "on_the_way"
    assert "paymentStatus" not in col.docs[0]
    svc.delivery_repo.complete_delivery.assert_not_awaited()
    svc._record_cash_settlement.assert_not_awaited()


def test_ensure_courier_holds_order_rechaza_al_desasignado(monkeypatch):
    svc, col = _servicio(monkeypatch, _order_doc(), "on_the_way", race_on_read=99)
    run(svc.ensure_courier_holds_order(ORDER_ID, COURIER_ID))
    col.docs[0]["deliveryPersonId"] = None  # lo desasignan justo despues de leer
    with pytest.raises(OrderValidationError) as exc:
        run(svc.ensure_courier_holds_order(ORDER_ID, COURIER_ID))
    assert exc.value.code == "ORDER_NOT_ACTIVE"


# --- limpieza de presencia al desasignar ------------------------------------


class FakeRedis:
    def __init__(self, loc):
        self.data = {f"presence:courier:{COURIER_ID}:loc": json.dumps(loc), f"presence:courier:{COURIER_ID}:online": "1"}

    def get(self, key):
        return self.data.get(key)

    def delete(self, *keys):
        for k in keys:
            self.data.pop(k, None)


def _antes_despues():
    antes = SimpleNamespace(id=ORDER_ID, deliveryPersonId=ObjectId(COURIER_ID))
    despues = SimpleNamespace(id=ORDER_ID, deliveryPersonId=None)
    return antes, despues


def test_desasignar_limpia_posicion_y_pedido_actual(monkeypatch):
    fake = FakeRedis({"orderId": ORDER_ID, "coordinates": [1, 2]})
    monkeypatch.setattr(rate_limit, "redis_client", fake)
    svc = OrderService()
    svc.delivery_repo = SimpleNamespace(clear_current_order=AsyncMock())
    antes, despues = _antes_despues()
    monkeypatch.setattr("services.couriers.courier_push.notify_courier_unassigned", AsyncMock())
    run(svc._notify_courier_unassigned(antes, despues, "modified"))
    svc.delivery_repo.clear_current_order.assert_awaited_once_with(COURIER_ID, ORDER_ID)
    assert f"presence:courier:{COURIER_ID}:loc" not in fake.data
    assert f"presence:courier:{COURIER_ID}:online" in fake.data  # sigue en linea


def test_desasignar_no_borra_la_posicion_de_otro_pedido(monkeypatch):
    fake = FakeRedis({"orderId": str(ObjectId()), "coordinates": [1, 2]})
    monkeypatch.setattr(rate_limit, "redis_client", fake)
    svc = OrderService()
    svc.delivery_repo = SimpleNamespace(clear_current_order=AsyncMock())
    run(svc._release_courier_tracking(ORDER_ID, COURIER_ID))
    assert f"presence:courier:{COURIER_ID}:loc" in fake.data


def test_limpieza_nunca_lanza(monkeypatch):
    monkeypatch.setattr(rate_limit, "redis_client", None)
    svc = OrderService()
    svc.delivery_repo = SimpleNamespace(clear_current_order=AsyncMock(side_effect=RuntimeError("mongo")))
    run(svc._release_courier_tracking(ORDER_ID, COURIER_ID))
