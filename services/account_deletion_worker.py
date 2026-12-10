"""Background worker to permanently delete accounts whose grace period has expired.

Apple App Store Guideline 5.1.1(v) requires that users can initiate account
deletion from within the app. Llego apps offer a 30-day grace period via the
`requestAccountDeletion` mutation, which sets `User.scheduledDeletionAt`.
This worker is responsible for the actual hard delete once that timestamp passes.
"""
import logging
from datetime import datetime, timezone

from bson import ObjectId

from clients import get_database
from repositories import (
    branches_repo,
    businesses_repo,
    delivery_persons_repo,
    orders_repo,
    store_locations_repo,
    users_repo,
)
from utils.s3 import delete_file

logger = logging.getLogger(__name__)


async def user_has_active_orders(user_id: str) -> bool:
    """True si el usuario tiene pedidos en curso como cliente, mensajero o dueño."""
    if await orders_repo.count_active_for_customer(user_id):
        return True
    courier = await delivery_persons_repo.get_by_user_id(user_id)
    if courier and await orders_repo.count_active_for_delivery_person(str(courier.id)):
        return True
    branches = await branches_repo.get_by_business_ids(
        [str(b.id) for b in await businesses_repo.get_by_owner(user_id)]
    )
    return bool(await orders_repo.count_active_for_branches([str(b.id) for b in branches]))


async def _deactivate_owned_businesses(user_id: str) -> None:
    """Desactiva (no borra) los negocios y sucursales del usuario."""
    for business in await businesses_repo.get_by_owner(user_id):
        if business.isActive:
            await businesses_repo.update(str(business.id), {"isActive": False})
        for branch in await branches_repo.get_by_business(str(business.id)):
            if branch.isActive or branch.acceptingOrders:
                await branches_repo.update(
                    str(branch.id), {"isActive": False, "acceptingOrders": False}
                )
            await store_locations_repo.set_active(store_id=str(branch.id), active=False)


async def delete_expired_accounts() -> int:
    """Hard-delete users whose `scheduledDeletionAt` is in the past.

    Returns the number of accounts removed.
    """
    db = get_database()
    now = datetime.now(timezone.utc)

    cursor = db["users"].find(
        {"scheduledDeletionAt": {"$ne": None, "$lte": now}},
        {"_id": 1, "avatar": 1},
    )
    expired = await cursor.to_list(length=None)

    removed = 0
    for doc in expired:
        user_id = str(doc["_id"])
        avatar = doc.get("avatar")
        try:
            # Primero cerrar el negocio a pedidos nuevos; si aún hay pedidos
            # en curso se pospone el borrado a la siguiente pasada.
            await _deactivate_owned_businesses(user_id)
            if await user_has_active_orders(user_id):
                logger.info(f"Account {user_id} deletion postponed: active orders")
                continue
            if avatar:
                try:
                    await delete_file(avatar)
                except Exception as exc:
                    logger.warning(f"Could not delete avatar for {user_id}: {exc}")
            await users_repo.bump_token_version(user_id)
            success = await users_repo.delete(user_id)
            if success:
                removed += 1
                logger.info(f"Account {user_id} permanently deleted (grace period expired)")
        except Exception as exc:
            logger.error(f"Error deleting expired account {user_id}: {exc}", exc_info=True)

    return removed
