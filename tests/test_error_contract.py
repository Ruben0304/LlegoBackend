"""Contrato de errores REST: todo cuerpo de error lleva un campo `code` estable.

El `code` comparte el set de safe_codes de GraphQL (schema/extensions.py),
para que la app pueda ramificar por codigo y no por status o por texto.
"""

import json
import os

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "https://s3.amazonaws.com")
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel
from slowapi.errors import RateLimitExceeded
from slowapi.wrappers import Limit
from limits import parse

from utils.exception_handler import global_exception_handler, http_exception_handler
from utils.rate_limit import rate_limit_exceeded_handler


def _make_app() -> FastAPI:
    """App mínima con los mismos handlers que main.py (y un fallo forzado)."""
    app = FastAPI()
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(Exception, global_exception_handler)
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"detail": jsonable_encoder(exc.errors()), "code": "VALIDATION_ERROR"},
        )

    @app.get("/raise/{status}")
    async def _raise(status: int):
        raise HTTPException(status_code=status, detail=f"error {status}")

    @app.get("/detalle-dict")
    async def _detalle_dict():
        raise HTTPException(status_code=400, detail={"code": "ALGO_PROPIO", "detalle": "x"})

    @app.get("/boom")
    async def _boom():
        raise RuntimeError("fallo inesperado")

    class _Cuerpo(BaseModel):
        nombre: str

    @app.post("/validado")
    async def _validado(cuerpo: _Cuerpo):
        return {"ok": cuerpo.nombre}

    return app


@pytest.fixture
def cliente(monkeypatch):
    # Evita tocar la BD de error_logs en el caso 500.
    monkeypatch.setattr("core.sandbox.is_sandbox", lambda: True)
    return TestClient(_make_app(), raise_server_exceptions=False)


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "UNAUTHENTICATED"),
        (403, "FORBIDDEN"),
        (409, "CONFLICT"),
        (422, "VALIDATION_ERROR"),
    ],
)
def test_http_exception_lleva_code_y_detail(cliente, status, code):
    resp = cliente.get(f"/raise/{status}")

    assert resp.status_code == status
    cuerpo = resp.json()
    assert cuerpo["code"] == code
    assert cuerpo["detail"] == f"error {status}"


def test_http_exception_4xx_generico_usa_validation_error(cliente):
    resp = cliente.get("/raise/404")

    assert resp.status_code == 404
    assert resp.json()["code"] == "VALIDATION_ERROR"


def test_http_exception_respeta_code_del_detail(cliente):
    resp = cliente.get("/detalle-dict")

    assert resp.status_code == 400
    cuerpo = resp.json()
    assert cuerpo["code"] == "ALGO_PROPIO"
    assert cuerpo["detail"]["code"] == "ALGO_PROPIO"


@pytest.mark.anyio
async def test_rate_limit_lleva_code_y_conserva_campos():
    resp = rate_limit_exceeded_handler(
        Request({"type": "http", "method": "GET", "path": "/x", "headers": []}),
        RateLimitExceeded(Limit(parse("5/minute"), lambda: "k", None, False, None, None, None, 1, False)),
    )

    assert resp.status_code == 429
    cuerpo = json.loads(resp.body)
    assert cuerpo["code"] == "RATE_LIMITED"
    assert cuerpo["error"] == "rate_limit_exceeded"
    assert cuerpo["message"]
    assert cuerpo["retry_after"] == "5 per 1 minute"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_validacion_lleva_code(cliente):
    resp = cliente.post("/validado", json={})

    assert resp.status_code == 422
    assert resp.json()["code"] == "VALIDATION_ERROR"


def test_error_500_lleva_code(cliente):
    resp = cliente.get("/boom")

    assert resp.status_code == 500
    cuerpo = resp.json()
    assert cuerpo["code"] == "INTERNAL_SERVER_ERROR"
    assert "detail" in cuerpo
    assert "error_id" in cuerpo
