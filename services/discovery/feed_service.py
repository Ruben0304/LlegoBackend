"""Feed service for personalized product recommendations."""

import asyncio
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from domain.orders import OrderStatus
from repositories import (
    branch_likes_repo,
    branches_repo,
    businesses_repo,
    favorites_cart_repo,
    orders_repo,
    products_repo,
    searches_repo,
)
from services.discovery.feed_models import ScoredFeedProduct  # noqa: F401
from services.discovery.feed_personal import FeedPersonalMixin
from services.discovery.feed_popular import FeedPopularMixin
from services.discovery.scoring_service import scoring_service
from utils.cache import mem_cache




class FeedService(FeedPersonalMixin, FeedPopularMixin):
    """
    Service for generating personalized product feed with multiple sections.

    8 Sections:
    1. Para Ti (Personalizado)
    2. Populares Cerca de Ti
    3. Trending Ahora
    4. Basado en tus Búsquedas
    5. Nuevos en tus Lugares Favoritos
    6. Los Más Favoriteados
    7. Cerca de Ti
    8. Te Podría Gustar
    """

    # --- Section 1: Para Ti ---
    PARA_TI_CATEGORY_AFFINITY = 0.35
    PARA_TI_BRANCH_AFFINITY = 0.20
    PARA_TI_RECENT_INTENT = 0.20
    PARA_TI_PROXIMITY = 0.15
    PARA_TI_RECENT_POPULARITY = 0.10

    # --- Section 2: Populares Cerca ---
    POPULARES_POPULARITY = 0.50
    POPULARES_PROXIMITY = 0.40
    POPULARES_FRESHNESS = 0.10

    # --- Section 3: Trending ---
    TRENDING_CLICKS = 0.40
    TRENDING_FAVORITES = 0.30
    TRENDING_CART = 0.20
    TRENDING_PROXIMITY = 0.10

    # --- Section 4: Basado en Búsquedas ---
    BUSQUEDAS_SEARCH_INTENT = 0.45
    BUSQUEDAS_CATEGORY_AFFINITY = 0.25
    BUSQUEDAS_BRANCH_AFFINITY = 0.20
    BUSQUEDAS_RECENT_POPULARITY = 0.10

    # --- Section 5: Nuevos en Lugares Favoritos ---
    NUEVOS_BRANCH_AFFINITY = 0.50
    NUEVOS_FRESHNESS = 0.30
    NUEVOS_POPULARITY = 0.20

    # --- Section 6: Más Favoriteados ---
    FAVORITEADOS_FAVORITES = 0.60
    FAVORITEADOS_CART = 0.25
    FAVORITEADOS_PROXIMITY = 0.15

    # --- Section 7: Cerca de Ti ---
    CERCA_PROXIMITY = 0.70
    CERCA_AVAILABILITY = 0.20
    CERCA_POPULARITY = 0.10

    # --- Section 8: Te Podría Gustar ---
    GUSTAR_CATEGORY_AFFINITY = 0.40
    GUSTAR_BRANCH_AFFINITY = 0.20
    GUSTAR_NOVELTY = 0.15
    GUSTAR_PROXIMITY = 0.15
    GUSTAR_RECENT_POPULARITY = 0.10

    # --- Section: Pide de Nuevo ---
    PIDE_NUEVO_RECENCY = 0.55
    PIDE_NUEVO_FREQUENCY = 0.35
    PIDE_NUEVO_PROXIMITY = 0.10

    # --- Section: Hora del Día ---
    HORA_DIA_RECENT_POPULARITY = 0.60
    HORA_DIA_PROXIMITY = 0.30
    HORA_DIA_FRESHNESS = 0.10

    @staticmethod
    def get_meal_context() -> tuple[str, str]:
        """Return a situational section title/description based on time of day and day of week."""
        now = datetime.now(timezone.utc)
        hour = now.hour
        is_weekend = now.weekday() >= 5  # Saturday=5, Sunday=6

        if 7 <= hour < 12:
            if is_weekend:
                return "Desayunos del Finde", "Para arrancar bien el fin de semana"
            return "Desayunos Populares", "Los más pedidos para el desayuno"
        elif 12 <= hour < 16:
            if is_weekend:
                return "El Almuerzo del Finde", "Los más pedidos los fines de semana"
            return "Para el Almuerzo", "Los favoritos a la hora del almuerzo"
        elif 16 <= hour < 20:
            return "Para Merendar", "Lo más popular para la merienda"
        elif 20 <= hour < 24:
            return "Para la Cena", "Los más pedidos en la noche"
        else:
            return "Antojos de Noche", "Para los que no se duermen con hambre"

    async def get_branch_ids_by_tipo(self, branch_tipo: str) -> Set[str]:
        """Fetch branch IDs filtered by tipo, restricted to approved businesses."""
        cache_key = f"feed:branch_ids:{branch_tipo}"
        cached = mem_cache.get(cache_key)
        if cached is not None:
            return cached
        approved_business_ids = await businesses_repo.get_ids_by_approval_status("approved")
        ids = await branches_repo.get_ids_by_tipo(branch_tipo.lower(), business_ids=approved_business_ids)
        result = set(ids)
        mem_cache.set(cache_key, result, ttl=300)
        return result

    def _normalize_score_map(self, raw_scores: Dict[str, float]) -> Dict[str, float]:
        """Normalize a score dictionary into the 0-1 range."""
        if not raw_scores:
            return {}

        positive_scores = {key: value for key, value in raw_scores.items() if value > 0}
        if not positive_scores:
            return {}

        max_value = max(positive_scores.values())
        if max_value <= 0:
            return {}

        return {key: min(value / max_value, 1.0) for key, value in positive_scores.items()}

    def _candidate_limit(self, limit: int) -> int:
        """Fetch extra candidates so later deduplication can backfill sections."""
        return max(limit * 3, 30)

    def _decay_factor(
        self, timestamp: Optional[datetime], half_life_days: float = 30.0
    ) -> float:
        """Apply an exponential time decay so recent actions weigh more."""
        if not timestamp:
            return 0.0

        if getattr(timestamp, "tzinfo", None) is not None:
            now = datetime.now(timestamp.tzinfo)
        else:
            now = datetime.now(timezone.utc).replace(tzinfo=None)

        age_seconds = max((now - timestamp).total_seconds(), 0.0)
        half_life_seconds = max(half_life_days * 86400, 1.0)
        return math.exp(-math.log(2) * (age_seconds / half_life_seconds))

    def _sort_scored_products(
        self, scored_products: List[ScoredFeedProduct]
    ) -> List[ScoredFeedProduct]:
        """Sort scored products with stable tie-breakers for more realistic ranking."""

        def sort_key(item: ScoredFeedProduct) -> tuple:
            created_at = getattr(item.product, "createdAt", None)
            created_ts = created_at.timestamp() if created_at else 0.0
            return (
                item.score,
                item.section_scores.get("recent_intent", 0.0),
                item.section_scores.get("category_affinity", 0.0),
                item.section_scores.get("branch_affinity", 0.0),
                item.section_scores.get("proximity", 0.0),
                item.section_scores.get("recent_popularity", 0.0),
                item.section_scores.get("freshness", 0.0),
                created_ts,
            )

        scored_products.sort(key=sort_key, reverse=True)
        return scored_products

    async def _prepare_products_with_proximity(
        self,
        products: List[Any],
        user_location: Optional[tuple],
        radius_km: Optional[float] = None,
    ) -> tuple[List[Any], Dict[str, float]]:
        """Build a proximity map and optionally trim items outside the requested radius."""
        if not products or not user_location:
            return products, {}

        scored_items = await scoring_service.score_products_by_branch(
            products,
            user_location,
            radius_km=radius_km,
        )
        proximity_map = {item.id: item.score for item in scored_items}

        if radius_km is not None:
            products = [product for product in products if str(product.id) in proximity_map]

        return products, proximity_map

    async def _build_recent_popularity_scores(
        self, days: int = 30
    ) -> Dict[str, float]:
        """Build recent popularity scores from clicks, favorites, and cart activity."""
        cache_key = f"feed:popularity_scores:{days}"
        cached = mem_cache.get(cache_key)
        if cached is not None:
            return cached

        recent_clicks_data, recent_favorites, recent_cart = await asyncio.gather(
            searches_repo.get_recent_activity(days),
            favorites_cart_repo.get_recent_activity("favorite", days),
            favorites_cart_repo.get_recent_activity("cart", days),
        )

        raw_scores: Dict[str, float] = {}

        for pid, data in recent_clicks_data.items():
            click_signal = data.get("clicks", 0) * 0.7 + data.get("unique_users", 0) * 0.3
            raw_scores[str(pid)] = raw_scores.get(str(pid), 0.0) + click_signal

        for pid, count in recent_favorites.items():
            raw_scores[str(pid)] = raw_scores.get(str(pid), 0.0) + count * 1.2

        for pid, count in recent_cart.items():
            raw_scores[str(pid)] = raw_scores.get(str(pid), 0.0) + count * 1.4

        result = self._normalize_score_map(raw_scores)
        mem_cache.set(cache_key, result, ttl=120)
        return result

    async def _build_para_ti_user_profile(self, user_id: str) -> Dict[str, Any]:
        """Build lightweight affinity maps and direct interaction sets for feed ranking."""
        (
            searches,
            favorite_items,
            cart_items,
            liked_branches,
            (delivered_orders, _),
        ) = await asyncio.gather(
            searches_repo.get_user_searches(user_id, limit=100),
            favorites_cart_repo.get_by_user(user_id, "favorite"),
            favorites_cart_repo.get_by_user(user_id, "cart"),
            branch_likes_repo.get_by_user(user_id),
            orders_repo.get_by_customer(user_id, status=OrderStatus.DELIVERED, limit=50),
        )

        interacted_product_ids: Set[str] = set()
        for search in searches:
            for clicked_item in search.clickedItems:
                if clicked_item.itemType == "product":
                    interacted_product_ids.add(str(clicked_item.itemId))

        favorite_product_ids = {str(item.productId) for item in favorite_items}
        cart_product_ids = {str(item.productId) for item in cart_items}

        interacted_product_ids.update(favorite_product_ids)
        interacted_product_ids.update(cart_product_ids)

        interacted_products = (
            await products_repo.get_by_ids(sorted(interacted_product_ids))
            if interacted_product_ids
            else []
        )
        products_by_id = {str(product.id): product for product in interacted_products}

        product_intent_raw: Dict[str, float] = {}
        category_affinity_raw: Dict[str, float] = {}
        branch_affinity_raw: Dict[str, float] = {}

        def add_product_signal(product_id: Any, weight: float) -> None:
            pid = str(product_id)
            product_intent_raw[pid] = product_intent_raw.get(pid, 0.0) + weight

            product = products_by_id.get(pid)
            if not product:
                return

            if getattr(product, "categoryId", None):
                category_id = str(product.categoryId)
                category_affinity_raw[category_id] = (
                    category_affinity_raw.get(category_id, 0.0) + weight
                )

            branch_id = str(product.branchId)
            branch_affinity_raw[branch_id] = branch_affinity_raw.get(branch_id, 0.0) + weight

        for search in searches:
            for clicked_item in search.clickedItems:
                if clicked_item.itemType != "product":
                    continue
                for click_time in clicked_item.clicks:
                    add_product_signal(
                        clicked_item.itemId,
                        1.0 * self._decay_factor(click_time, half_life_days=14.0),
                    )

        for favorite_item in favorite_items:
            add_product_signal(
                favorite_item.productId,
                2.0
                * self._decay_factor(
                    getattr(favorite_item, "createdAt", None), half_life_days=30.0
                ),
            )

        for cart_item in cart_items:
            add_product_signal(
                cart_item.productId,
                2.4
                * self._decay_factor(
                    getattr(cart_item, "createdAt", None), half_life_days=21.0
                ),
            )

        for branch_like in liked_branches:
            branch_id = str(branch_like.branchId)
            branch_affinity_raw[branch_id] = branch_affinity_raw.get(branch_id, 0.0) + (
                1.6
                * self._decay_factor(
                    getattr(branch_like, "createdAt", None), half_life_days=45.0
                )
            )

        # Completed orders are the strongest purchase signal (weight 3.5, 60-day half-life)
        for order in delivered_orders:
            order_time = getattr(order, "completedAt", None) or getattr(order, "createdAt", None)
            for item in order.items:
                if item.itemType != "product":
                    continue
                add_product_signal(
                    item.itemId,
                    3.5 * self._decay_factor(order_time, half_life_days=60.0),
                )

        return {
            "product_intent": self._normalize_score_map(product_intent_raw),
            "category_affinity": self._normalize_score_map(category_affinity_raw),
            "branch_affinity": self._normalize_score_map(branch_affinity_raw),
            "favorite_products": favorite_product_ids,
            "cart_products": cart_product_ids,
        }












    def _deduplicate_sections(
        self,
        sections: List[List[ScoredFeedProduct]],
        target_limit: Optional[int] = None,
    ) -> List[List[ScoredFeedProduct]]:
        """
        Remove duplicate products across sections, keeping first occurrence and
        backfilling each section with the next unique candidates available.

        Args:
            sections: List of section results (each is a list of ScoredFeedProduct)

        Returns:
            Deduplicated sections
        """
        seen_ids: Set[str] = set()
        deduplicated_sections = []

        for section in sections:
            deduplicated_section = []
            for scored_product in section:
                pid = str(scored_product.product.id)
                if pid not in seen_ids:
                    seen_ids.add(pid)
                    deduplicated_section.append(scored_product)
                    if target_limit is not None and len(deduplicated_section) >= target_limit:
                        break
            deduplicated_sections.append(deduplicated_section)

        return deduplicated_sections



# Singleton instance
feed_service = FeedService()
