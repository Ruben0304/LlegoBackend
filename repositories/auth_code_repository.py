"""Códigos de un solo uso del login con Apple (se canjean por el JWT en POST /apple/exchange)."""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from clients import get_database

CODE_TTL_SECONDS = 60


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class AuthCodeRepository:
    collection_name = "auth_codes"

    def _get_collection(self):
        return get_database()[self.collection_name]

    async def issue(self, user_id: str, state: str) -> str:
        """Crea un código atado al `state`. Solo se guardan los hashes, no el código."""
        code = secrets.token_urlsafe(32)
        await self._get_collection().insert_one(
            {
                "_id": _hash(code),
                "stateHash": _hash(state),
                "userId": str(user_id),
                "expiresAt": datetime.now(timezone.utc)
                + timedelta(seconds=CODE_TTL_SECONDS),
            }
        )
        return code

    async def redeem(self, code: str, state: str) -> Optional[str]:
        """user_id si el código existe, no caducó y el state coincide; lo borra atómicamente.

        Un state erróneo no lo consume (quien no conoce el state no puede quemar el código).
        El filtro de expiresAt es necesario: el monitor TTL de Mongo tarda hasta ~60 s.
        """
        doc = await self._get_collection().find_one_and_delete(
            {
                "_id": _hash(code),
                "stateHash": _hash(state),
                "expiresAt": {"$gt": datetime.now(timezone.utc)},
            }
        )
        return doc["userId"] if doc else None


auth_code_repo = AuthCodeRepository()
