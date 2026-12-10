"""ENVIRONMENT vale "production" por defecto: /docs, /redoc, /openapi.json y GraphiQL
solo existen con ENVIRONMENT=development explícito.

Cada caso arranca un intérprete aparte, porque main.py decide las rutas al importarse.
El webhook sin secreto (en ambos entornos) lo cubre test_fase1_pedidos_y_negocios.py.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent

_SCRIPT = """
from fastapi.testclient import TestClient
import main
c = TestClient(main.app)  # sin 'with': no ejecuta el lifespan (ni Mongo)
h = {"Accept": "text/html"}
print(*[c.get(r, headers=h).status_code for r in ("/docs", "/redoc", "/openapi.json", "/graphql")])
"""


def _estados(entorno):
    env = {**os.environ, "ENVIRONMENT": entorno}
    r = subprocess.run([sys.executable, "-c", _SCRIPT], cwd=RAIZ, env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout.split()[-4:]


def test_docs_y_graphiql_cerrados_en_produccion():
    assert _estados("production") == ["404", "404", "404", "404"]


def test_docs_y_graphiql_abiertos_solo_en_development():
    assert _estados("development") == ["200", "200", "200", "200"]


def test_el_default_de_settings_es_production():
    from core.config import Settings

    assert Settings.model_fields["environment"].default == "production"


def test_arranque_exige_secreto_de_trondealer_solo_con_usdt_habilitado(monkeypatch, caplog):
    import main
    from core.config import settings

    monkeypatch.setattr(settings, "trondealer_webhook_secret", "")
    monkeypatch.setattr(main, "is_development", False)
    monkeypatch.setattr(main, "ENABLED_PAYMENT_METHOD_TYPES", {"cash"})
    with caplog.at_level("CRITICAL"):
        main.verificar_secreto_trondealer()  # no aborta, avisa
    assert "TRONDEALER_WEBHOOK_SECRET" in caplog.text

    monkeypatch.setattr(main, "ENABLED_PAYMENT_METHOD_TYPES", {"cash", "usdt"})
    with pytest.raises(RuntimeError):
        main.verificar_secreto_trondealer()

    monkeypatch.setattr(settings, "trondealer_webhook_secret", "s")
    main.verificar_secreto_trondealer()
