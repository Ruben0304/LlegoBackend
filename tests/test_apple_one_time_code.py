"""Login con Apple: el redirect lleva un código de un solo uso, no el JWT (necesita MongoDB local)."""
import asyncio
import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "https://s3.amazonaws.com")
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")

import httpx
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
from slowapi.errors import RateLimitExceeded

from api.endpoints import apple_auth
from core.config import settings
from repositories import auth_code_repository
from utils.auth import decode_access_token
from utils.rate_limit import limiter, rate_limit_exceeded_handler

STATE = "state-de-prueba"
USER = SimpleNamespace(
    id="64b000000000000000000001",
    email="ana@example.com",
    name="Ana",
    phone=None,
    role="customer",
    createdAt=datetime(2026, 1, 1),
)


class TestAppleOneTimeCode(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        mongo = AsyncIOMotorClient(settings.mongodb_url)
        self.addAsyncCleanup(lambda: mongo.close())
        self.db = mongo["llego_unit_apple_codes"]
        await self.db["auth_codes"].delete_many({})
        limiter.reset()

        app = FastAPI()
        app.state.limiter = limiter
        app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
        app.include_router(apple_auth.router)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)

        for p in (
            patch.object(auth_code_repository, "get_database", return_value=self.db),
            patch.object(apple_auth.users_repo, "get_by_id", AsyncMock(return_value=USER)),
        ):
            p.start()
            self.addCleanup(p.stop)

    async def _callback(self):
        """POST /apple/callback con Apple simulado; devuelve los parámetros del redirect."""
        apple_auth._pending_states[STATE] = {"nonce": "n", "redirect_uri": "llego://auth/callback"}
        with patch.object(apple_auth, "verify_id_token", return_value={"email": USER.email, "sub": "s"}), \
             patch.object(apple_auth.auth_repo, "upsert_social_user", AsyncMock(return_value=USER)):
            resp = await self.client.post(
                "/apple/callback", data={"id_token": "x", "state": STATE}, follow_redirects=False
            )
        self.assertEqual(resp.status_code, 303)
        return parse_qs(urlparse(resp.headers["location"]).query)

    def _exchange(self, code, state=STATE):
        return self.client.post("/apple/exchange", json={"code": code, "state": state})

    async def test_redirect_lleva_code_y_no_el_jwt(self):
        q = await self._callback()
        self.assertEqual(q["state"], [STATE])
        self.assertNotIn("token", q)
        self.assertGreaterEqual(len(q["code"][0]), 43)  # token_urlsafe(32): 256 bits
        doc = await self.db["auth_codes"].find_one({})
        self.assertNotEqual(doc["_id"], q["code"][0])  # solo se guarda el hash

    async def test_modo_legacy_anade_token_ademas_del_code(self):
        with patch.object(settings, "apple_redirect_legacy_token", True):
            q = await self._callback()
        self.assertIn("code", q)
        self.assertEqual(decode_access_token(q["token"][0])["user_id"], USER.id)

    async def test_canje_correcto_una_vez_y_segundo_falla(self):
        code = (await self._callback())["code"][0]
        resp = await self._exchange(code)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(decode_access_token(body["access_token"])["user_id"], USER.id)
        self.assertEqual(body["token_type"], "bearer")
        self.assertEqual(body["user"]["email"], USER.email)
        self.assertEqual((await self._exchange(code)).status_code, 400)

    async def test_code_caducado_falla(self):
        code = (await self._callback())["code"][0]
        await self.db["auth_codes"].update_many(
            {}, {"$set": {"expiresAt": datetime.now(timezone.utc) - timedelta(seconds=1)}}
        )
        self.assertEqual((await self._exchange(code)).status_code, 400)

    async def test_state_distinto_falla_y_no_quema_el_code(self):
        code = (await self._callback())["code"][0]
        self.assertEqual((await self._exchange(code, "otro-state")).status_code, 400)
        self.assertEqual((await self._exchange(code)).status_code, 200)

    async def test_code_inexistente_falla(self):
        self.assertEqual((await self._exchange("no-existe")).status_code, 400)

    async def test_canje_concurrente_un_solo_ganador(self):
        code = (await self._callback())["code"][0]
        resps = await asyncio.gather(*(self._exchange(code) for _ in range(8)))
        self.assertEqual(sorted(r.status_code for r in resps), [200] + [400] * 7)

    async def test_rate_limit_del_canje(self):
        statuses = [(await self._exchange("x")).status_code for _ in range(11)]
        self.assertEqual(statuses[-1], 429)


if __name__ == "__main__":
    unittest.main()
