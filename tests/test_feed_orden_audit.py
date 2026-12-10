"""setFeedSectionOrden deja constancia de quién cambia el orden del feed."""

import asyncio
import logging
import os
from unittest.mock import AsyncMock, MagicMock

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import pytest

import schema.feed.mutations as feed_mutations


@pytest.fixture
def repo(monkeypatch):
    fake = MagicMock()
    fake.get_orden_map = AsyncMock(return_value={"trending": 2})
    fake.set_orden = AsyncMock()
    fake.clear_orden = AsyncMock()
    monkeypatch.setattr(feed_mutations, "feed_section_config_repo", fake)
    monkeypatch.setattr(feed_mutations, "require_role", lambda jwt, info, roles: "admin-123")
    return fake


def _call(orden):
    return asyncio.run(
        feed_mutations.FeedMutation().set_feed_section_orden(
            info=MagicMock(), section_id="trending", orden=orden, jwt="x"
        )
    )


def test_logs_actor_previous_and_new_orden(repo, caplog):
    with caplog.at_level(logging.INFO, logger=feed_mutations.logger.name):
        _call(0)
    repo.set_orden.assert_awaited_once_with("trending", 0)
    msg = caplog.records[-1].getMessage()
    assert "user_id=admin-123" in msg and "section_id=trending" in msg
    assert "orden_anterior=2" in msg and "orden_nuevo=0" in msg


def test_logs_when_pin_is_removed(repo, caplog):
    with caplog.at_level(logging.INFO, logger=feed_mutations.logger.name):
        _call(None)
    repo.clear_orden.assert_awaited_once_with("trending")
    assert "orden_nuevo=None" in caplog.records[-1].getMessage()


def test_invalid_orden_is_not_logged(repo, caplog):
    with caplog.at_level(logging.INFO, logger=feed_mutations.logger.name):
        with pytest.raises(Exception, match="mayor o igual a 0"):
            _call(-1)
    assert not caplog.records
