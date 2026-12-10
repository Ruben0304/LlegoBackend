"""Fase 0 de la auditoría (21 oct 2026): nada de secretos en endpoints públicos.

- `/health/redis` devolvía parte de la URL de Redis, contraseña incluida.
- Ningún archivo del repo lleva la URL de la base de producción.
"""

import os
import re
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "https://s3.amazonaws.com")
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")

import pytest

import utils.rate_limit as rate_limit
from core.config import settings

RAIZ = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def jwt_secret():
    with patch.object(settings, "jwt_secret", "test-jwt-secret-fase0"):
        yield


def test_health_redis_no_muestra_la_url(monkeypatch):
    falso = MagicMock()
    falso.info.return_value = {"redis_version": "7.2"}
    monkeypatch.setattr(rate_limit, "redis_client", falso)
    monkeypatch.setattr(settings, "redis_url", "redis://default:secreto123@redis.internal:6379")
    estado = rate_limit.get_redis_status()
    assert estado == {"connected": True, "version": "7.2"}

    falso.ping.side_effect = ConnectionError("redis://default:secreto123@redis.internal:6379 caído")
    estado = rate_limit.get_redis_status()
    assert "secreto123" not in str(estado)
    assert estado["connected"] is False


def test_ningun_archivo_versionado_lleva_credenciales_de_mongo():
    archivos = subprocess.run(
        ["git", "ls-files"], cwd=RAIZ, capture_output=True, text=True, check=True
    ).stdout.split()
    patron = re.compile(r"mongodb(\+srv)?://[^\s:/@\"'$]+:[^\s@\"'$]+@")
    culpables = []
    for nombre in archivos:
        ruta = RAIZ / nombre
        if nombre.endswith(".example") or not ruta.is_file():
            continue
        try:
            texto = ruta.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if patron.search(texto):
            culpables.append(nombre)
    assert culpables == []
