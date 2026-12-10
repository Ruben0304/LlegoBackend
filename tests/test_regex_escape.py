"""#21: la entrada de usuario en $regex se escapa (`.*` o `(` no son regex)."""

import asyncio
import os
import re
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import repositories.error_log_repository as error_logs
import repositories.payment_method_repository as payment_methods
import repositories.searches_repository as searches
import repositories.tutorial_repository as tutorials


class _Cursor:
    def sort(self, *a, **k):
        return self

    skip = limit = sort

    async def to_list(self, length=None):
        return []


class _Coleccion:
    def __init__(self):
        self.filters = []

    def find(self, flt=None, *a, **k):
        self.filters.append(flt)
        return _Cursor()

    async def find_one(self, flt=None, *a, **k):
        self.filters.append(flt)
        return None

    async def count_documents(self, flt=None, *a, **k):
        self.filters.append(flt)
        return 0

    def aggregate(self, pipeline, *a, **k):
        self.filters.append(pipeline)
        return _Cursor()


def _regexes(obj):
    """Todos los valores de $regex dentro de un filtro o pipeline."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "$regex":
                yield v
            else:
                yield from _regexes(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _regexes(v)


def _run(module, coro_factory):
    col = _Coleccion()
    db = MagicMock()
    db.__getitem__.return_value = col
    with patch.object(module, "get_database", return_value=db):
        asyncio.run(coro_factory())
    found = list(_regexes(col.filters))
    assert found, "el repositorio no construyó ningún $regex"
    return found


CASES = [
    (tutorials, lambda t: tutorials.TutorialRepository().search(t)),
    (error_logs, lambda t: error_logs.ErrorLogRepository().get_paginated(search=t)),
    (searches, lambda t: searches.SearchesRepository().get_popular_products_for_query(t)),
    (payment_methods, lambda t: payment_methods.PaymentMethodRepository().get_by_code(t)),
]


@pytest.mark.parametrize("module,call", CASES)
@pytest.mark.parametrize("texto", [".*", "(", "a|b", "[x"])
def test_texto_del_usuario_es_literal(module, call, texto):
    for pattern in _run(module, lambda: call(texto)):
        compiled = re.compile(pattern, re.I)  # "(" sin escapar lanzaría re.error
        assert compiled.search("cualquier otro texto") is None
        assert compiled.search(f"xx{texto}xx" if "^" not in pattern else texto)
