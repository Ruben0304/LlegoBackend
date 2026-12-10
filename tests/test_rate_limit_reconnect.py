"""#17: si Redis no responde, el rate limit cuenta en memoria y reintenta la conexión."""

import os
import time

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import pytest

from utils import rate_limit


class _Pipe:
    def __init__(self, store):
        self.store = store

    def incr(self, key):
        self.store[key] = int(self.store.get(key, 0)) + 1

    def expire(self, key, ttl):
        pass

    def execute(self):
        pass


class FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def pipeline(self):
        return _Pipe(self.store)


@pytest.fixture(autouse=True)
def _estado(monkeypatch):
    monkeypatch.setattr(rate_limit, "redis_client", None)
    monkeypatch.setattr(rate_limit, "_next_redis_retry", 0.0)
    rate_limit._memory_fallback.clear()
    yield
    rate_limit._memory_fallback.clear()


def test_reintenta_y_vuelve_a_redis(monkeypatch):
    llamadas = []
    fake = FakeRedis()

    def conectar():
        llamadas.append(1)
        if len(llamadas) == 1:
            raise ConnectionError("caído")
        return fake

    monkeypatch.setattr(rate_limit, "_connect_redis", conectar)

    # 1er intento: Redis caído -> sigue en memoria, sin lanzar
    hilo = rate_limit._schedule_redis_retry()
    hilo.join(2)
    assert rate_limit.redis_client is None
    assert rate_limit.check_rate_limit("ip:1", "auth") == (True, 1)
    assert fake.store == {}

    # Dentro del intervalo no se reintenta
    assert rate_limit._schedule_redis_retry() is None
    assert len(llamadas) == 1

    # Vencido el intervalo, Redis responde y se usa
    monkeypatch.setattr(rate_limit, "_next_redis_retry", 0.0)
    rate_limit.check_rate_limit("ip:1", "auth")  # lanza el reintento en segundo plano
    for _ in range(100):
        if rate_limit.redis_client is fake:
            break
        time.sleep(0.02)
    assert rate_limit.redis_client is fake
    assert rate_limit.check_rate_limit("ip:2", "auth") == (True, 1)
    assert any(k.startswith("ratelimit:auth:ip:2:") for k in fake.store)


def test_la_peticion_no_espera_al_reintento(monkeypatch):
    def lento():
        time.sleep(0.5)
        raise ConnectionError("caído")

    monkeypatch.setattr(rate_limit, "_connect_redis", lento)
    t0 = time.monotonic()
    assert rate_limit.check_rate_limit("ip:3", "auth") == (True, 1)
    assert rate_limit.peek_rate_limit("ip:3", "auth") is True
    assert time.monotonic() - t0 < 0.3


def test_con_redis_conectado_no_reintenta(monkeypatch):
    monkeypatch.setattr(rate_limit, "redis_client", FakeRedis())
    monkeypatch.setattr(
        rate_limit, "_connect_redis", lambda: pytest.fail("no debe reconectar")
    )
    assert rate_limit._schedule_redis_retry() is None
    assert rate_limit.check_rate_limit("ip:4", "auth") == (True, 1)
