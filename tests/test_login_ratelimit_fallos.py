"""Rate limit de login: solo cuentan los fallos, por IP+correo y por IP; y topes de pedidos/pagos."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import schema.auth.mutations as auth_mutations
import schema.orders.mutations as order_mutations
import schema.payments.mutations as payment_mutations
import utils.rate_limit as rate_limit
from schema.auth.types import LoginInput
from utils.auth import create_access_token

USER_ID = "507f1f77bcf86cd799439011"


@pytest.fixture(autouse=True)
def entorno(monkeypatch):
    monkeypatch.setattr(rate_limit, "redis_client", None)
    rate_limit._memory_fallback.clear()


def _info(ip="1.1.1.1", user_id=None):
    request = SimpleNamespace(headers={}, client=SimpleNamespace(host=ip))
    info = MagicMock()
    info.context = {"user_id": user_id, "request": request}
    return info


def _usuario():
    from datetime import datetime
    return SimpleNamespace(
        id=USER_ID, email="ana@x.com", role="customer", name="Ana", phone=None, createdAt=datetime(2026, 1, 1)
    )


def _login(monkeypatch, correcto, ip, email="ana@x.com"):
    repo = SimpleNamespace(authenticate_user=AsyncMock(return_value=_usuario() if correcto else None))
    monkeypatch.setattr(auth_mutations, "auth_repo", repo)
    return asyncio.run(
        auth_mutations.AuthMutation().login(info=_info(ip), input=LoginInput(email=email, password="x"))
    )


def _fallar(monkeypatch, ip, email="ana@x.com", veces=1):
    for _ in range(veces):
        with pytest.raises(Exception, match="Invalid email or password"):
            _login(monkeypatch, False, ip, email)


def test_login_correcto_no_gasta_cupo(monkeypatch):
    for _ in range(100):
        assert _login(monkeypatch, True, "1.1.1.1").access_token


def test_pocos_fallos_no_bloquean_login_correcto(monkeypatch):
    _fallar(monkeypatch, "1.1.1.1", veces=3)  # antes ~3 fallos bloqueaban la IP
    assert _login(monkeypatch, True, "1.1.1.1").access_token


def test_par_ip_correo_se_bloquea_tras_8_fallos(monkeypatch):
    _fallar(monkeypatch, "1.1.1.1", veces=8)
    with pytest.raises(Exception, match="Demasiados intentos"):
        _login(monkeypatch, True, "1.1.1.1")


def test_fallos_en_un_correo_no_bloquean_otro_correo_de_la_misma_ip(monkeypatch):
    _fallar(monkeypatch, "1.1.1.1", "victima@x.com", veces=8)
    assert _login(monkeypatch, True, "1.1.1.1", "otra@x.com").access_token


def test_fallos_desde_otra_ip_no_bloquean_a_la_victima(monkeypatch):
    _fallar(monkeypatch, "9.9.9.9", "ana@x.com", veces=8)
    assert _login(monkeypatch, True, "1.1.1.1").access_token


def test_tope_por_ip_con_correos_distintos(monkeypatch):
    for i in range(60):
        _fallar(monkeypatch, "1.1.1.1", f"u{i}@x.com")
    with pytest.raises(Exception, match="Demasiados intentos"):
        _login(monkeypatch, True, "1.1.1.1", "ana@x.com")
    assert _login(monkeypatch, True, "2.2.2.2").access_token  # otra IP sigue pasando


def test_mismo_mensaje_usuario_inexistente_y_clave_mala(monkeypatch):
    # authenticate_user devuelve None en ambos casos: el mensaje no distingue.
    with pytest.raises(Exception) as e1:
        _login(monkeypatch, False, "1.1.1.1", "noexiste@x.com")
    with pytest.raises(Exception) as e2:
        _login(monkeypatch, False, "1.1.1.1", "ana@x.com")
    assert str(e1.value) == str(e2.value) == "Invalid email or password"


def test_peek_no_consume():
    for _ in range(100):
        assert rate_limit.peek_rate_limit("ip", "login_fail_ip")


# ---------------------------------------------------------------- pedidos y pagos


def test_mutaciones_de_dinero_tienen_tope(monkeypatch):
    token = create_access_token({"user_id": USER_ID, "role": "customer"})
    monkeypatch.setattr(payment_mutations, "payment_service", SimpleNamespace(
        confirm_payment_sent=AsyncMock(side_effect=ValueError("sin pago")),
        initiate_payment=AsyncMock(side_effect=ValueError("sin pago")),
    ))
    monkeypatch.setattr(order_mutations, "order_service", SimpleNamespace(
        cancel_order=AsyncMock(side_effect=ValueError("sin pedido")),
    ))
    pagos = payment_mutations.PaymentMutation()
    pedidos = order_mutations.OrderMutation()
    llamadas = [
        ("sin pago", 30, lambda: pagos.confirm_payment_sent(info=_info(), paymentAttemptId="a", jwt=token)),
        ("sin pedido", 20, lambda: pedidos.cancel_order(info=_info(), orderId="o", jwt=token)),
    ]
    for mensaje, tope, llamar in llamadas:
        for _ in range(tope):
            with pytest.raises(Exception, match=mensaje):
                asyncio.run(llamar())
        with pytest.raises(Exception, match="Rate limit exceeded"):
            asyncio.run(llamar())
