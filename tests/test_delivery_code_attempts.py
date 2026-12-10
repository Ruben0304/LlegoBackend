"""El contador de intentos del código de entrega no puede saltarse el límite.

Sin Mongo se usan dobles que respetan las garantías del motor: `AsyncMongo`
ejecuta cada operación entera bajo un cerrojo y cede el turno al cruzar un
`await`, así que varias corrutinas se pisan igual que en un servidor real;
`AsyncMongoLento` añade espera bajo cerrojo para atacarlo desde varios hilos.
"""

import asyncio
import threading
from types import SimpleNamespace

import pytest
from orders_patch import patch_orders
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

import services.orders_service as orders_service_mod

MAX_INTENTOS = 5
CODIGO = "4821"
MSG_LIMITE = "Demasiados intentos con el código de entrega. Pide ayuda a soporte."
FALLO = r"incorrecto"
MSG_INCORRECTO = "Codigo de entrega incorrecto"

pytestmark = pytest.mark.asyncio


class ColeccionAtomica:
    """Doble de `delivery_code_attempts` con semántica de documento único."""

    def __init__(self):
        self.lock = threading.Lock()
        self.docs = {}

    def _cumple(self, doc, filtro):
        for campo, condicion in filtro.items():
            if campo == "_id":
                continue
            if isinstance(condicion, dict) and "$lt" in condicion:
                if not doc.get(campo, 0) < condicion["$lt"]:
                    return False
            elif doc.get(campo) != condicion:
                return False
        return True

    def _aplicar(self, doc, cambio):
        nuevo = dict(doc)
        if isinstance(cambio, list):
            for etapa in cambio:
                nuevo.update(etapa.get("$set", {}))
            return nuevo
        for operador, valores in cambio.items():
            for campo, valor in valores.items():
                if operador == "$inc":
                    nuevo[campo] = nuevo.get(campo, 0) + valor
                elif operador == "$set":
                    nuevo[campo] = valor
                elif operador == "$setOnInsert":
                    nuevo.setdefault(campo, valor)
        return nuevo

    def _insertar(self, order_id, cambio):
        nuevo = self._aplicar({"_id": order_id}, cambio)
        self.docs[order_id] = nuevo
        return nuevo

    def _find_one_and_update(self, filtro, cambio, upsert=False, return_document=None):
        # Como MongoDB: por defecto (BEFORE) un upsert que crea el documento devuelve None.
        despues = return_document == ReturnDocument.AFTER
        with self.lock:
            order_id = filtro["_id"]
            doc = self.docs.get(order_id)
            if doc is None:
                if not upsert:
                    return None
                nuevo = self._insertar(order_id, cambio)
                return nuevo if despues else None
            if not self._cumple(doc, filtro):
                # Con upsert MongoDB choca con el _id único; sin upsert no toca nada.
                if upsert:
                    raise DuplicateKeyError("E11000 duplicate key error")
                return None
            self.docs[order_id] = self._aplicar(doc, cambio)
            return self.docs[order_id] if despues else doc

    def _update_one(self, filtro, cambio, upsert=False):
        with self.lock:
            order_id = filtro["_id"]
            doc = self.docs.get(order_id)
            if doc is None:
                if upsert:
                    self._insertar(order_id, cambio)
                return
            if self._cumple(doc, filtro):
                self.docs[order_id] = self._aplicar(doc, cambio)

    def _delete_one(self, filtro):
        with self.lock:
            self.docs.pop(filtro["_id"], None)

    def failed(self, order_id):
        with self.lock:
            doc = self.docs.get(order_id)
            return None if doc is None else doc.get("failed")

    def seed(self, order_id, fallos):
        with self.lock:
            self.docs[order_id] = {"_id": order_id, "failed": fallos}


class AsyncMongo(ColeccionAtomica):
    async def find_one_and_update(self, filtro, cambio, upsert=False, return_document=None):
        return self._find_one_and_update(filtro, cambio, upsert, return_document)

    async def find_one(self, filtro, *_a, **_k):
        await asyncio.sleep(0)
        with self.lock:
            doc = self.docs.get(filtro["_id"])
            return dict(doc) if doc is not None and self._cumple(doc, filtro) else None

    async def update_one(self, filtro, cambio, upsert=False):
        await asyncio.sleep(0)
        return self._update_one(filtro, cambio, upsert)

    async def delete_one(self, filtro):
        await asyncio.sleep(0)
        return self._delete_one(filtro)


class AsyncMongoLento(ColeccionAtomica):
    """Como `AsyncMongo`, pero cada operación duerme dentro del cerrojo: así los
    hilos se pisan de verdad y un contador de lectura + escritura fallaría."""

    async def find_one_and_update(self, filtro, cambio, upsert=False, return_document=None):
        await asyncio.sleep(0.001)
        return self._find_one_and_update(filtro, cambio, upsert, return_document)

    async def find_one(self, filtro, *_a, **_k):
        await asyncio.sleep(0.001)
        with self.lock:
            doc = self.docs.get(filtro["_id"])
            return dict(doc) if doc is not None and self._cumple(doc, filtro) else None

    async def delete_one(self, filtro):
        await asyncio.sleep(0.001)
        return self._delete_one(filtro)


def _pedido(**cambios):
    datos = dict(
        id="p1",
        deliveryVerificationCode=CODIGO,
        status=orders_service_mod.OrderStatus.ON_THE_WAY,
        deliveryPersonId="dp1",
        deliveryMode="pickup",
        branchId="b1",
        paymentMethod="cash",
    )
    datos.update(cambios)
    return SimpleNamespace(**datos)


async def _check(servicio, order_id, pedido, codigo):
    # asyncio.run no admite kwargs: se pasan posicionales.
    return await servicio._check_delivery_code(order_id, pedido, codigo)


def _async(valor):
    async def _fn(*_a, **_k):
        return valor

    return _fn


def _servicio(monkeypatch, contador):
    servicio = orders_service_mod.order_service
    monkeypatch.setattr(servicio, "orders_repo", SimpleNamespace(get_by_id=None))
    monkeypatch.setattr(
        "clients.mongodb_client.get_database",
        lambda: {"delivery_code_attempts": contador},
    )
    return servicio


async def _intento(servicio, codigo):
    try:
        await servicio._check_delivery_code("p1", _pedido(), codigo)
        return "ok"
    except (ValueError, DuplicateKeyError) as exc:
        return str(exc)


@pytest.fixture
def contador():
    return AsyncMongo()


async def test_cinco_codigos_incorrectos_bloquean_el_pedido(monkeypatch, contador):
    servicio = _servicio(monkeypatch, contador)
    for fallos in range(1, MAX_INTENTOS + 1):
        with pytest.raises(ValueError, match=FALLO):
            await servicio._check_delivery_code("p1", _pedido(), "0000")
        assert contador.failed("p1") == fallos
    assert contador.failed("p1") == MAX_INTENTOS

    # El 6º ya no cuenta: ni se incrementa ni se deja pasar con el código bueno.
    with pytest.raises(ValueError, match="Demasiados intentos"):
        await servicio._check_delivery_code("p1", _pedido(), "0000")
    assert contador.failed("p1") == MAX_INTENTOS


async def test_primer_codigo_erroneo_dice_incorrecto_no_limite(monkeypatch, contador):
    servicio = _servicio(monkeypatch, contador)
    assert await _intento(servicio, "0000") == MSG_INCORRECTO
    assert contador.failed("p1") == 1


async def test_codigo_correcto_no_consume_un_fallo(monkeypatch, contador):
    servicio = _servicio(monkeypatch, contador)
    contador.seed("p1", 4)
    await servicio._check_delivery_code("p1", _pedido(), f"  {CODIGO} ")
    assert contador.failed("p1") == 4
    with pytest.raises(ValueError, match=FALLO):
        await servicio._check_delivery_code("p1", _pedido(), "0000")
    assert contador.failed("p1") == MAX_INTENTOS
    with pytest.raises(ValueError, match="Demasiados intentos"):
        await servicio._check_delivery_code("p1", _pedido(), CODIGO)
    assert contador.failed("p1") == MAX_INTENTOS


async def test_codigo_correcto_crea_el_contador_en_cero(monkeypatch, contador):
    servicio = _servicio(monkeypatch, contador)
    await servicio._check_delivery_code("p1", _pedido(), CODIGO)
    assert contador.failed("p1") == 0


async def test_unlock_delivery_code_resetea_el_contador(monkeypatch, contador):
    servicio = _servicio(monkeypatch, contador)
    contador.seed("p1", MAX_INTENTOS)
    comentarios = []

    async def add_comment(order_id, comentario):
        comentarios.append(comentario)
        return _pedido()

    servicio.orders_repo.get_by_id = _async(_pedido())
    servicio.orders_repo.add_comment = add_comment

    await servicio.unlock_delivery_code("p1", "cliente confirmó por teléfono")
    assert contador.failed("p1") is None
    assert "cliente confirmó por teléfono" in comentarios[0].message
    await servicio._check_delivery_code("p1", _pedido(), CODIGO)
    with pytest.raises(ValueError, match=FALLO):
        await servicio._check_delivery_code("p1", _pedido(), "0000")
    assert contador.failed("p1") == 1


async def test_incrementos_simultaneos_nunca_pasan_de_cinco(monkeypatch):
    for _ in range(40):
        contador = AsyncMongo()
        servicio = _servicio(monkeypatch, contador)
        mensajes = await asyncio.gather(
            *(_intento(servicio, "0000") for _ in range(40))
        )
        # Los 40 fallan; solo MAX_INTENTOS consumen un fallo.
        assert mensajes.count(MSG_INCORRECTO) == MAX_INTENTOS
        assert mensajes.count(MSG_LIMITE) == 40 - MAX_INTENTOS
        assert contador.failed("p1") == MAX_INTENTOS


async def test_inicializacion_simultanea_no_deja_pasar_mas_de_cinco(monkeypatch, contador):
    servicio = _servicio(monkeypatch, contador)
    mensajes = await asyncio.gather(
        *(_intento(servicio, "0000") for _ in range(20)),
        _intento(servicio, CODIGO),
    )
    # El código correcto solo se canjea si quedaba margen; el límite nunca se supera.
    assert sum(m in (MSG_INCORRECTO, MSG_LIMITE) for m in mensajes) >= 20
    assert contador.failed("p1") == MAX_INTENTOS


async def test_entrega_por_mensajero_y_recogida_comparten_el_limite(monkeypatch, contador):
    servicio = _servicio(monkeypatch, contador)
    pedido = _pedido(
        status=orders_service_mod.OrderStatus.READY_FOR_PICKUP,
        deliveryMode="pickup",
    )
    monkeypatch.setattr(servicio, "orders_repo", SimpleNamespace(get_by_id=_async(pedido)))
    monkeypatch.setattr(servicio, "_is_cash_payment_method", _async(False))


    class Acceso:
        async def require_branch_access(self, *_):
            return None

    async def update_status(*_a, **_k):
        return pedido

    async def complete_delivery(*_a, **_k):
        return None

    patch_orders(monkeypatch, "access_checker", Acceso())
    monkeypatch.setattr(servicio, "update_status", update_status)
    monkeypatch.setattr(
        servicio,
        "delivery_repo",
        SimpleNamespace(
            get_by_user_id=_async(SimpleNamespace(id="dp1", currentOrderId="p1")),
            complete_delivery=complete_delivery,
        ),
    )

    en_camino = _pedido()
    for _ in range(3):
        with pytest.raises(ValueError, match=FALLO):
            await servicio.deliver_pickup_order("p1", "u1", "0000")
    servicio.orders_repo.get_by_id = _async(en_camino)
    for _ in range(2):
        with pytest.raises(ValueError, match=FALLO):
            await servicio.confirm_delivery("p1", "u1", "0000")
    assert contador.failed("p1") == MAX_INTENTOS
    servicio.orders_repo.get_by_id = _async(pedido)
    with pytest.raises(ValueError, match="Demasiados intentos"):
        await servicio.deliver_pickup_order("p1", "u1", CODIGO)


async def test_incrementos_desde_varios_hilos_nunca_pasan_de_cinco(monkeypatch):
    contador = AsyncMongoLento()
    servicio = orders_service_mod.order_service
    monkeypatch.setattr(servicio, "orders_repo", SimpleNamespace(get_by_id=None))
    monkeypatch.setattr(
        "clients.mongodb_client.get_database",
        lambda: {"delivery_code_attempts": contador},
    )

    def intento():
        try:
            asyncio.run(_check(servicio, "p1", _pedido(), "0000"))
            return "ok"
        except (ValueError, DuplicateKeyError) as exc:
            return str(exc)

    resultados = []
    hilos = [threading.Thread(target=lambda: resultados.append(intento())) for _ in range(40)]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join()

    # Un contador con lectura + escritura dejaría pasar más de MAX_INTENTOS.
    assert resultados.count(MSG_INCORRECTO) == MAX_INTENTOS
    assert resultados.count(MSG_LIMITE) == 40 - MAX_INTENTOS
    assert contador.failed("p1") == MAX_INTENTOS
