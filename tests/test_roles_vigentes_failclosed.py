"""M6: si la carga inicial de roles falla, los roles privilegiados se deniegan y se reintenta."""
import asyncio

import pytest

from utils import roles_vigentes


@pytest.fixture(autouse=True)
def estado(monkeypatch):
    monkeypatch.setattr(roles_vigentes, "_vigentes", None)
    monkeypatch.setattr(roles_vigentes, "_exigir_carga", False)


def test_sin_lectura_y_con_arranque_exigido_se_deniegan_los_privilegiados(monkeypatch):
    roles_vigentes.exigir_carga()
    for rol in roles_vigentes.ROLES_PRIVILEGIADOS:
        assert roles_vigentes.rol_vigente("u1", rol) == "customer"
    assert roles_vigentes.rol_vigente("u1", "merchant") == "merchant"


def test_con_lectura_valida_vuelve_a_conceder(monkeypatch):
    roles_vigentes.exigir_carga()
    monkeypatch.setattr(roles_vigentes, "_vigentes", {r: set() for r in roles_vigentes.ROLES_PRIVILEGIADOS})
    roles_vigentes._vigentes["admin"].add("u1")
    assert roles_vigentes.rol_vigente("u1", "admin") == "admin"
    assert roles_vigentes.rol_vigente("u2", "admin") == "customer"


def test_mantener_reintenta_con_backoff_y_luego_pasa_al_intervalo(monkeypatch):
    esperas, intentos = [], []

    async def dormir(s):
        esperas.append(s)
        if len(esperas) == 5:
            raise asyncio.CancelledError

    async def refrescar(db=None):
        intentos.append(1)
        if len(intentos) < 3:
            raise RuntimeError("mongo caído")
        monkeypatch.setattr(roles_vigentes, "_vigentes", {r: set() for r in roles_vigentes.ROLES_PRIVILEGIADOS})

    monkeypatch.setattr(roles_vigentes.asyncio, "sleep", dormir)
    monkeypatch.setattr(roles_vigentes, "refrescar", refrescar)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(roles_vigentes.mantener())
    # 1s, 2s, 4s fallando/cargando; ya cargado, cada INTERVALO_S
    assert esperas == [1, 2, 4, roles_vigentes.INTERVALO_S, roles_vigentes.INTERVALO_S]
    assert len(intentos) == 4
