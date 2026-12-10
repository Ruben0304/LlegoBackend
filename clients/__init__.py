"""Clients module exports."""
from clients.mongodb_client import get_database, connect_to_mongo, close_mongo_connection
from clients.qdrant_client import (
    get_qdrant_client,
    connect_to_qdrant,
    close_qdrant_connection,
    create_collection,
    delete_by_mongo_id,
    ensure_collections_and_indexes,
    ensure_payload_indexes,
)
from clients.ia_client import get_ia_client, get_ia_sync_client, connect_to_ia, close_ia_connection
from clients.lifespan import lifespan

__all__ = [
    # MongoDB
    "get_database",
    "connect_to_mongo",
    "close_mongo_connection",
    # Qdrant
    "get_qdrant_client",
    "connect_to_qdrant",
    "close_qdrant_connection",
    "create_collection",
    "delete_by_mongo_id",
    "ensure_collections_and_indexes",
    "ensure_payload_indexes",
    # IA (API compatible con OpenAI)
    "get_ia_client",
    "get_ia_sync_client",
    "connect_to_ia",
    "close_ia_connection",
    # Lifespan
    "lifespan",
]
