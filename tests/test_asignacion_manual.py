"""Asignación manual de mensajero (admin): validación previa y aceptación posterior.

Sin MongoDB: repositorios sustituidos por dobles."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

from domain.orders import OrderStatus
from services.couriers import delivery_service
from services.orders.service import OrderService

ORDER_ID = str(ObjectId())
COURIER_ID = str(ObjectId())
USER_ID = str(ObjectId())


def run(coro):
    return asyncio.run(coro)


def _order(status=OrderStatus.AWAITING_DELIVERY_ACCEPTANCE, courier=None):
    return SimpleNamespace(id=ORDER_ID, status=status, deliveryPersonId=courier, paymentMethod="cash")


@pytest.fixture
def repos(monkeypatch):
    courier = SimpleNamespace(id=COURIER_ID, approved=True, vehicleType="moto")
    orders = SimpleNamespace(
        get_by_id=AsyncMock(return_value=_order()),
        get_current_delivery=AsyncMock(return_value=None),
        assign_delivery_person=AsyncMock(return_value=_order(courier=COURIER_ID)),
        clear_delivery_person=AsyncMock(),
    )
    couriers = SimpleNamespace(
        get_by_id=AsyncMock(return_value=courier), assign_order=AsyncMock(return_value=courier)
    )
    monkeypatch.setattr(delivery_service, "orders_repo", orders)
    monkeypatch.setattr(delivery_service, "delivery_persons_repo", couriers)
    import services.couriers.courier_push as courier_push

    monkeypatch.setattr(courier_push, "notify_courier_assigned_by_admin", AsyncMock())
    return SimpleNamespace(orders=orders, couriers=couriers, courier=courier)


def _asignar():
    return run(delivery_service.assign_manually(ORDER_ID, COURIER_ID, None))


def test_asignacion_valida_escribe_pedido_y_mensajero(repos):
    assert _asignar().deliveryPersonId == COURIER_ID
    kwargs = repos.orders.assign_delivery_person.await_args.kwargs
    assert kwargs["only_unassigned_in_statuses"] == delivery_service.MANUAL_ASSIGN_STATUSES
    repos.couriers.assign_order.assert_awaited_once_with(COURIER_ID, ORDER_ID)


def test_mensajero_inexistente_no_escribe_nada(repos):
    repos.couriers.get_by_id.return_value = None
    with pytest.raises(Exception, match="Mensajero no encontrado"):
        _asignar()
    repos.orders.assign_delivery_person.assert_not_awaited()


def test_mensajero_ocupado_no_escribe_nada(repos):
    repos.orders.get_current_delivery.return_value = _order(OrderStatus.ON_THE_WAY, COURIER_ID)
    with pytest.raises(Exception, match="ya tiene un pedido en curso"):
        _asignar()
    repos.orders.assign_delivery_person.assert_not_awaited()


@pytest.mark.parametrize("status", [OrderStatus.CANCELLED, OrderStatus.DELIVERED, OrderStatus.ON_THE_WAY])
def test_pedido_finalizado_o_en_marcha_no_admite_asignacion(repos, status):
    repos.orders.get_by_id.return_value = _order(status)
    with pytest.raises(Exception, match="no admite asignación"):
        _asignar()
    repos.orders.assign_delivery_person.assert_not_awaited()


def test_pedido_ya_asignado_a_otro_no_admite_asignacion(repos):
    repos.orders.get_by_id.return_value = _order(courier=str(ObjectId()))
    with pytest.raises(Exception, match="no admite asignación"):
        _asignar()


def test_si_otro_se_adelanta_la_escritura_condicional_falla(repos):
    repos.orders.assign_delivery_person.return_value = None
    with pytest.raises(Exception, match="ya no admite asignación"):
        _asignar()
    repos.couriers.assign_order.assert_not_awaited()


def test_si_falla_la_segunda_escritura_se_deshace_la_primera(repos):
    repos.couriers.assign_order.return_value = None
    with pytest.raises(Exception, match="No se pudo asignar"):
        _asignar()
    repos.orders.clear_delivery_person.assert_awaited_once_with(ORDER_ID, expected_delivery_person_id=COURIER_ID)


def test_mensajero_sin_vehiculo_o_sin_aprobar_no_se_asigna(repos):
    repos.courier.vehicleType = None
    with pytest.raises(Exception, match="vehículo"):
        _asignar()
    repos.courier.vehicleType, repos.courier.approved = "moto", False
    with pytest.raises(Exception, match="no está aprobado"):
        _asignar()


# --- la aceptación del mensajero asignado a mano completa la transición

@pytest.fixture
def servicio():
    svc = OrderService()
    courier = SimpleNamespace(id=COURIER_ID, vehicleType="moto", currentOrderId=None)
    svc._require_delivery_person = AsyncMock(return_value=courier)
    svc._is_cash_payment_method = AsyncMock(return_value=True)
    svc.orders_repo = SimpleNamespace(
        get_by_id=AsyncMock(return_value=_order(courier=COURIER_ID)),
        get_current_delivery=AsyncMock(),
        set_delivery_person=AsyncMock(),
    )
    svc.delivery_repo = SimpleNamespace(assign_order=AsyncMock())
    svc.update_status = AsyncMock(
        return_value=SimpleNamespace(status=OrderStatus.ACCEPTED, deliveryPersonId=COURIER_ID)
    )
    return svc


def test_aceptar_un_pedido_asignado_por_admin_avanza_a_accepted_en_efectivo(servicio):
    run(servicio.accept_order_for_payment(ORDER_ID, USER_ID))
    assert servicio.update_status.await_args.args[1] == OrderStatus.ACCEPTED
    servicio.orders_repo.set_delivery_person.assert_not_awaited()  # ya estaba reservado


def test_aceptar_un_pedido_asignado_por_admin_avanza_a_pending_payment_en_prepago(servicio):
    servicio._is_cash_payment_method.return_value = False
    run(servicio.accept_order_for_payment(ORDER_ID, USER_ID))
    assert servicio.update_status.await_args.args[1] == OrderStatus.PENDING_PAYMENT


def test_reintento_con_la_transicion_ya_hecha_devuelve_el_pedido(servicio):
    hecho = _order(OrderStatus.ACCEPTED, COURIER_ID)
    servicio.orders_repo.get_by_id.return_value = hecho
    assert run(servicio.accept_order_for_payment(ORDER_ID, USER_ID)) is hecho
    servicio.update_status.assert_not_awaited()


# --- la condición de la escritura, contra MongoDB real (base temporal, solo local)

def test_la_escritura_condicional_solo_deja_pasar_a_un_mensajero(monkeypatch):
    import os
    import uuid
    from datetime import datetime
    from urllib.parse import urlparse

    from motor.motor_asyncio import AsyncIOMotorClient

    import repositories.orders_repository as orders_repository

    uri = os.environ.get("MONGODB_URL", "")
    if urlparse(uri).hostname not in {"localhost", "127.0.0.1"}:
        pytest.skip("hace falta un MongoDB local en MONGODB_URL")

    async def caso():
        client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=2000)
        nombre = f"llego_asignacion_test_{uuid.uuid4().hex}"
        coleccion = client[nombre]["orders"]
        repo = orders_repository.OrderRepository()
        monkeypatch.setattr(repo, "_get_collection", lambda: coleccion)
        monkeypatch.setattr(repo, "_doc_to_order", lambda doc: doc)  # basta el documento crudo
        try:
            estados = delivery_service.MANUAL_ASSIGN_STATUSES
            a, b = str(ObjectId()), str(ObjectId())
            libre, cancelado = ObjectId(), ObjectId()
            await coleccion.insert_many([
                {"_id": libre, "status": "awaiting_delivery_acceptance", "deliveryPersonId": None},
                {"_id": cancelado, "status": "cancelled", "deliveryPersonId": None},
            ])
            ahora = datetime.utcnow()
            primero = await repo.assign_delivery_person(str(libre), a, ahora, only_unassigned_in_statuses=estados)
            segundo = await repo.assign_delivery_person(str(libre), b, ahora, only_unassigned_in_statuses=estados)
            finalizado = await repo.assign_delivery_person(str(cancelado), a, ahora, only_unassigned_in_statuses=estados)

            assert str(primero["deliveryPersonId"]) == a
            assert segundo is None and finalizado is None
            assert str((await coleccion.find_one({"_id": libre}))["deliveryPersonId"]) == a
            assert (await coleccion.find_one({"_id": cancelado}))["deliveryPersonId"] is None
        finally:
            await client.drop_database(nombre)
            client.close()

    run(caso())
