"""Tests de services.ia_service y services.embeddings.embedding_service (sin red ni IA real)."""
import asyncio
import os
from types import SimpleNamespace

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import pytest
from pydantic import BaseModel

from core.config import settings
from services import ia_service
from services.embeddings.embedding_service import EmbeddingService, EmbeddingsDisabledError
from services.ia_service import IAResponseError, extract_json, generate_json


class Item(BaseModel):
    nombre: str
    precio: float


class Lista(BaseModel):
    productos: list[Item]


# ---------- extract_json ----------

def test_extract_json_plain():
    assert extract_json('{"a": 1}') == '{"a": 1}'


def test_extract_json_strips_code_fence():
    assert extract_json('```json\n{"a": 1}\n```') == '{"a": 1}'


def test_extract_json_strips_surrounding_text():
    assert extract_json('Aquí tienes: {"a": [1, 2]} ¡listo!') == '{"a": [1, 2]}'


def test_extract_json_without_json_returns_text():
    assert extract_json("no hay nada") == "no hay nada"


# ---------- generate_json ----------

class FakeChat:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        content = self.replies.pop(0)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


def _patch_client(monkeypatch, replies):
    chat = FakeChat(replies)
    client = SimpleNamespace(chat=SimpleNamespace(completions=chat))
    monkeypatch.setattr(ia_service, "get_ia_client", lambda: client)
    return chat


def test_generate_json_parses_fenced_response(monkeypatch):
    chat = _patch_client(monkeypatch, ['```json\n{"productos":[{"nombre":"Café","precio":1.5}]}\n```'])
    out = asyncio.run(generate_json(Lista, ["menú"], system="Extrae productos"))
    assert out.productos[0].nombre == "Café"
    assert out.productos[0].precio == 1.5
    sent = chat.calls[0]
    assert sent["model"] == settings.ia_model
    assert "response_format" not in sent  # el modo estricto no es fiable con Gemma
    assert "Extrae productos" in sent["messages"][0]["content"]
    assert "productos" in sent["messages"][0]["content"]  # el esquema va en el prompt


def test_generate_json_retries_with_error_feedback(monkeypatch):
    # 1ª respuesta: precio como texto con símbolo -> inválido; 2ª: correcta
    chat = _patch_client(
        monkeypatch,
        ['{"productos":[{"nombre":"Café","precio":"$1.50"}]}', '{"productos":[{"nombre":"Café","precio":1.5}]}'],
    )
    out = asyncio.run(generate_json(Lista, ["menú"]))
    assert out.productos[0].precio == 1.5
    assert len(chat.calls) == 2
    retry_msgs = chat.calls[1]["messages"]
    assert retry_msgs[-1]["role"] == "user" and "no es válida" in retry_msgs[-1]["content"]


def test_generate_json_gives_up_after_attempts(monkeypatch):
    chat = _patch_client(monkeypatch, ["basura", "más basura", "y más"])
    with pytest.raises(IAResponseError, match="validation failed"):
        asyncio.run(generate_json(Lista, ["x"], attempts=3))
    assert len(chat.calls) == 3


def test_generate_json_sends_images_as_data_urls(monkeypatch):
    chat = _patch_client(monkeypatch, ['{"productos":[]}'])
    asyncio.run(generate_json(Lista, ["mira", (b"\x89PNG", "image/png")]))
    content = chat.calls[0]["messages"][1]["content"]
    assert content[0] == {"type": "text", "text": "mira"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


# ---------- EmbeddingService ----------

class FakeEmbeddings:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        n = len(kwargs["input"])
        # devuelve los datos DESORDENADOS para comprobar que se respeta `index`
        data = [SimpleNamespace(index=i, embedding=[float(i)] * kwargs["dimensions"]) for i in range(n)]
        return SimpleNamespace(data=list(reversed(data)))


@pytest.fixture
def emb(monkeypatch):
    fake = FakeEmbeddings()
    monkeypatch.setattr(
        "services.embeddings.embedding_service.get_ia_sync_client",
        lambda: SimpleNamespace(embeddings=fake),
    )
    return EmbeddingService(), fake


def test_embedding_requests_configured_dimension(emb):
    svc, fake = emb
    vec = svc.generate_embedding("pizza")
    assert len(vec) == settings.embedding_dimension
    assert fake.calls[0]["dimensions"] == settings.embedding_dimension
    assert fake.calls[0]["model"] == settings.ia_embedding_model


def test_embedding_query_gets_instruction_but_document_does_not(emb):
    svc, fake = emb
    svc.generate_embedding("pizza", task_type=settings.query_task_type)
    svc.generate_embedding("pizza")
    assert fake.calls[0]["input"][0].startswith("Instruct: ")
    assert fake.calls[0]["input"][0].endswith("Query: pizza")
    assert fake.calls[1]["input"] == ["pizza"]


def test_embedding_batch_keeps_order_and_chunks(emb, monkeypatch):
    svc, fake = emb
    monkeypatch.setattr("services.embeddings.embedding_service._BATCH", 2)
    out = svc.generate_embeddings_batch(["a", "b", "c"])
    assert len(out) == 3
    assert len(fake.calls) == 2  # 2 + 1
    assert out[0][0] == 0.0 and out[1][0] == 1.0  # orden por `index`, no el de llegada


def test_embedding_batch_empty_makes_no_request(emb):
    svc, fake = emb
    assert svc.generate_embeddings_batch([]) == []
    assert fake.calls == []


def test_embeddings_disabled_when_model_is_empty(monkeypatch):
    monkeypatch.setattr(settings, "ia_embedding_model", "")
    called = []
    monkeypatch.setattr(
        "services.embeddings.embedding_service.get_ia_sync_client",
        lambda: called.append(1),
    )
    with pytest.raises(EmbeddingsDisabledError, match="desactivados"):
        EmbeddingService()
    assert called == []  # ni siquiera pide el cliente de la IA
