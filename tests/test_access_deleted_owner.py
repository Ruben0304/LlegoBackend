"""AccessChecker: un dueno/manager inexistente o con el borrado de cuenta vencido
no conserva poderes (defensa en profundidad hasta la siguiente pasada del worker).

Sin Mongo: repos y lectura de `users` sustituidos por fakes.
"""

import asyncio
import os
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import pytest
from bson import ObjectId

import services.access.access_checker as ac

OWNER = ObjectId()
MANAGER = ObjectId()
BRANCH_ID = str(ObjectId())
BUSINESS_ID = str(ObjectId())


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def users(monkeypatch):
    """`users` colección fake: dict _id -> documento. Cuenta las lecturas."""
    docs = {OWNER: {"_id": OWNER}, MANAGER: {"_id": MANAGER}}
    find_one = AsyncMock(side_effect=lambda q, proj=None: docs.get(q["_id"]))
    db = {"users": SimpleNamespace(find_one=find_one)}
    monkeypatch.setattr(ac, "get_database", lambda: db)
    monkeypatch.setattr(
        ac.branches_repo,
        "get_by_id",
        AsyncMock(return_value=SimpleNamespace(businessId=BUSINESS_ID, managerIds=[MANAGER])),
    )
    monkeypatch.setattr(
        ac.businesses_repo, "get_by_id", AsyncMock(return_value=SimpleNamespace(ownerId=OWNER))
    )
    monkeypatch.setattr(ac.business_access_repo, "get_by_user_and_business", AsyncMock(return_value=None))
    docs["find_one"] = find_one
    return docs


def test_active_owner_and_manager_pass(users):
    assert run(ac.access_checker.check_branch_access(str(OWNER), BRANCH_ID)) == (True, None)
    assert run(ac.access_checker.check_branch_access(str(MANAGER), BRANCH_ID)) == (True, None)
    assert run(ac.access_checker.check_business_access(str(OWNER), BUSINESS_ID, require_owner=True)) == (True, None)


def test_pending_deletion_inside_grace_period_still_passes(users):
    users[OWNER]["scheduledDeletionAt"] = datetime.utcnow() + timedelta(days=3)
    assert run(ac.access_checker.check_branch_access(str(OWNER), BRANCH_ID))[0] is True


@pytest.mark.parametrize("who", ["owner", "manager"])
@pytest.mark.parametrize("state", ["missing", "expired"])
def test_missing_or_expired_user_is_denied(users, who, state):
    uid = OWNER if who == "owner" else MANAGER
    if state == "missing":
        del users[uid]
    else:
        users[uid]["scheduledDeletionAt"] = datetime.utcnow() - timedelta(seconds=1)
    checker = ac.access_checker
    assert run(checker.check_branch_access(str(uid), BRANCH_ID))[0] is False
    assert run(checker.check_business_access(str(uid), BUSINESS_ID))[0] is False
    if who == "owner":
        assert run(checker.check_branch_access(str(uid), BRANCH_ID, require_owner=True))[0] is False
        assert run(checker.check_business_access(str(uid), BUSINESS_ID, require_owner=True))[0] is False


def test_business_level_access_of_deleted_user_is_denied(users, monkeypatch):
    other = ObjectId()  # tiene BusinessAccess activo pero no existe en users
    monkeypatch.setattr(
        ac.business_access_repo,
        "get_by_user_and_business",
        AsyncMock(return_value=SimpleNamespace(expiresAt=None, isActive=True)),
    )
    assert run(ac.access_checker.check_business_access(str(other), BUSINESS_ID))[0] is False


def test_one_projected_read_and_no_read_for_strangers(users):
    find_one = users["find_one"]
    run(ac.access_checker.check_branch_access(str(OWNER), BRANCH_ID))
    assert find_one.await_count == 1
    assert find_one.await_args.args[1] == {"scheduledDeletionAt": 1}
    find_one.reset_mock()
    assert run(ac.access_checker.check_branch_access(str(ObjectId()), BRANCH_ID))[0] is False
    find_one.assert_not_awaited()


def test_invalid_user_id_is_denied(users, monkeypatch):
    monkeypatch.setattr(
        ac.businesses_repo, "get_by_id", AsyncMock(return_value=SimpleNamespace(ownerId="no-oid"))
    )
    assert run(ac.access_checker.check_branch_access("no-oid", BRANCH_ID))[0] is False
