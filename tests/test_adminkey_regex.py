"""adminKey comparada en tiempo constante (sin romper con caracteres no ASCII)."""

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "https://s3.amazonaws.com")
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")

import pytest

import schema.businesses.mutations as business_mutations
import schema.businesses.queries as business_queries
from core.config import settings

KEY = "clave-admin-de-prueba"


def _consulta(admin_key):
    return asyncio.run(
        business_queries.BusinessQuery().admin_businesses_by_status(MagicMock(), admin_key=admin_key)
    )


def test_query_usa_compare_digest_y_acepta_la_clave():
    repo = MagicMock(get_by_approval_status=AsyncMock(return_value=[]))
    with patch.object(settings, "admin_api_key", KEY), \
         patch.object(business_queries, "businesses_repo", repo), \
         patch.object(business_queries.secrets, "compare_digest", wraps=business_queries.secrets.compare_digest) as cmp:
        assert _consulta(KEY) == []
        cmp.assert_called_once()


@pytest.mark.parametrize("mala", ["", "otra", KEY + "x", "clavé-ñ-no-ascii"])
def test_query_rechaza_claves_malas_sin_reventar(mala):
    with patch.object(settings, "admin_api_key", KEY):
        with pytest.raises(Exception, match="No autorizado"):
            _consulta(mala)


def test_query_sin_clave_configurada_rechaza():
    with patch.object(settings, "admin_api_key", ""):
        with pytest.raises(Exception, match="No autorizado"):
            _consulta("")


@pytest.mark.parametrize("mala", ["otra", "clavé-ñ-no-ascii"])
def test_mutations_rechazan_claves_malas_sin_reventar(mala):
    with patch.object(settings, "admin_api_key", KEY):
        business_mutations._require_admin(MagicMock(), None, KEY)
        with pytest.raises(Exception, match="No autorizado"):
            business_mutations._require_admin(MagicMock(), None, mala)
