import os

import pytest

# El default de la app es "production" (sin /docs ni GraphiQL); los tests asumen development.
# Debe fijarse antes de que se importe core.config.
os.environ.setdefault("ENVIRONMENT", "development")
# test_security.py asume este valor al crearse el singleton de settings; sin esto depende del orden de import.
os.environ.setdefault("ADMIN_API_KEY", "test-admin-key-unit-tests-only")


@pytest.fixture(autouse=True)
def _usuarios_existen_para_sesiones(monkeypatch):
    """Los tests firman JWT de usuarios inventados; para `sesion_vigente` (un `tv` de usuario inexistente
    es una sesión revocada) todos existen con tokenVersion 0, sin tocar Mongo. test_session_revocation
    sustituye esta colección por la suya."""
    import utils.token_version as token_version

    class _Usuarios:
        def find_one(self, filtro, proyeccion=None):
            return {}

    monkeypatch.setattr(token_version, "_coleccion", lambda: _Usuarios())
    token_version._cache.clear()
    yield
    token_version._cache.clear()
