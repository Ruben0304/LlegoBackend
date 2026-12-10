"""Secciones personalizadas del feed."""

import asyncio
from typing import Any, Dict, List, Optional, Set
from repositories import (
    orders_repo,
    products_repo,
    searches_repo,
)

from services.discovery.feed_models import ScoredFeedProduct


class FeedPersonalMixin:
    """Secciones personalizadas del feed."""

    async def get_para_ti_section(
        self,
        user_id: str,
        user_location: Optional[tuple],
        branch_ids: Set[str],
        limit: int = 10,
        radius_km: Optional[float] = None,
        all_products: Optional[List[Any]] = None,
    ) -> List[ScoredFeedProduct]:
        """
        Section 1: Para Ti (Personalizado)
        category affinity (35%) + branch affinity (20%) + recent intent (20%)
        + proximity (15%) + recent popularity (10%)
        """
        products = [
            p
            for p in (all_products or [])
            if str(p.branchId) in branch_ids and getattr(p, "availability", False)
        ]
        if not products:
            return []

        products, proximity_map = await self._prepare_products_with_proximity(
            products,
            user_location,
            radius_km=radius_km,
        )
        if not products:
            return []

        user_profile, recent_popularity_scores = await asyncio.gather(
            self._build_para_ti_user_profile(user_id),
            self._build_recent_popularity_scores(days=30),
        )

        # Calculate scores
        scored_products = []
        for product in products:
            pid = str(product.id)
            category_id = str(product.categoryId) if getattr(product, "categoryId", None) else None

            category_affinity = (
                user_profile["category_affinity"].get(category_id, 0.0)
                if category_id
                else 0.0
            )
            branch_affinity = user_profile["branch_affinity"].get(str(product.branchId), 0.0)
            recent_intent = user_profile["product_intent"].get(pid, 0.0)
            proximity = proximity_map.get(pid, 0.0)
            recent_popularity = recent_popularity_scores.get(pid, 0.0)

            # Final score
            final_score = (
                category_affinity * self.PARA_TI_CATEGORY_AFFINITY
                + branch_affinity * self.PARA_TI_BRANCH_AFFINITY
                + recent_intent * self.PARA_TI_RECENT_INTENT
                + proximity * self.PARA_TI_PROXIMITY
                + recent_popularity * self.PARA_TI_RECENT_POPULARITY
            )

            scored_products.append(
                ScoredFeedProduct(
                    product=product,
                    score=final_score,
                    section_scores={
                        "category_affinity": category_affinity,
                        "branch_affinity": branch_affinity,
                        "recent_intent": recent_intent,
                        "proximity": proximity,
                        "recent_popularity": recent_popularity,
                    },
                )
            )

        # Sort and limit
        self._sort_scored_products(scored_products)
        return scored_products[: self._candidate_limit(limit)]

    async def get_qdrant_recomendado_section(
        self,
        user_id: str,
        branch_ids: Set[str],
        limit: int = 10,
        all_products: Optional[List[Any]] = None,
    ) -> List[ScoredFeedProduct]:
        """
        Section: Especialmente para Ti (Qdrant Vector Similarity)
        Prefers the user's precomputed taste vector (nightly job) for a single
        cheap vector search. Falls back to a live recommend over favorites+cart
        when no taste vector exists yet (e.g. a brand-new user). Falls back
        silently to [] if Qdrant is unavailable or the user has no history.
        """
        try:
            import uuid as _uuid
            from clients import get_qdrant_client
            from qdrant_client.models import (
                RecommendInput,
                RecommendQuery,
                RecommendStrategy,
            )

            _UUID_NS = _uuid.UUID("b1e7a000-0000-0000-0000-000000000000")

            user_profile = await self._build_para_ti_user_profile(user_id)

            qdrant_client = get_qdrant_client()
            results = None

            # 1) Preferred: a single search against the user's precomputed taste
            #    vector (recalculated nightly). Captures the full weighted/decayed
            #    history, not just the latest favorites+cart.
            from services.discovery.taste_vector_service import get_user_taste_vector

            taste_vector = await get_user_taste_vector(user_id)
            if taste_vector:
                response = await qdrant_client.query_points(
                    collection_name="products",
                    query=taste_vector,
                    limit=limit * 3,
                )
                results = response.points if hasattr(response, "points") else response

            # 2) Fallback: live recommend over favorites+cart (taste vector not
            #    computed yet — e.g. a brand-new user before the nightly job).
            if not results:
                positive_mongo_ids: List[str] = list(user_profile["favorite_products"])
                for pid in user_profile["cart_products"]:
                    if pid not in positive_mongo_ids:
                        positive_mongo_ids.append(pid)

                if not positive_mongo_ids:
                    return []

                # Cap at 10 positives — enough for Qdrant vector averaging
                positive_uuids = [
                    str(_uuid.uuid5(_UUID_NS, mid)) for mid in positive_mongo_ids[:10]
                ]

                response = await qdrant_client.query_points(
                    collection_name="products",
                    query=RecommendQuery(
                        # BEST_SCORE scores each candidate by its max similarity to
                        # ANY positive (favorite/cart) instead of to their averaged
                        # centroid. Respects diverse tastes (e.g. sushi AND cake)
                        # instead of recommending the muddy middle.
                        recommend=RecommendInput(
                            positive=positive_uuids,
                            strategy=RecommendStrategy.BEST_SCORE,
                        )
                    ),
                    limit=limit * 3,
                )
                results = response.points if hasattr(response, "points") else response

            if not results:
                return []

            # Exclude products the user already explicitly interacted with
            excluded_ids = user_profile["favorite_products"] | user_profile["cart_products"]

            qdrant_score_map: Dict[str, float] = {}
            recommended_order: List[str] = []
            for r in results:
                mongo_id = r.payload.get("mongo_id")
                if mongo_id and mongo_id not in excluded_ids:
                    qdrant_score_map[mongo_id] = float(r.score)
                    recommended_order.append(mongo_id)

            if not recommended_order:
                return []

            # Intersect with all_products pool (respects branch_tipo filter + availability)
            products_by_id = {
                str(p.id): p
                for p in (all_products or [])
                if str(p.branchId) in branch_ids and getattr(p, "availability", False)
            }

            scored_products = []
            for mongo_id in recommended_order:
                product = products_by_id.get(mongo_id)
                if product:
                    score = qdrant_score_map[mongo_id]
                    scored_products.append(
                        ScoredFeedProduct(
                            product=product,
                            score=score,
                            section_scores={"qdrant_similarity": score},
                        )
                    )

            # Diversify so the section is not flooded by a single branch/category
            # (nearest-neighbours cluster heavily). Relevance still dominates.
            from services.discovery.recommendation_diversity import diversify

            def _branch_key(sp):
                bid = getattr(sp.product, "branchId", None)
                return str(bid) if bid else None

            def _category_key(sp):
                cid = getattr(sp.product, "categoryId", None)
                return str(cid) if cid else None

            return diversify(
                scored_products,
                score_fn=lambda sp: sp.score,
                key_fns=[_branch_key, _category_key],
                penalty=0.1,
                limit=self._candidate_limit(limit),
            )

        except Exception as e:
            print(f"[Feed] Qdrant recommend error: {type(e).__name__}: {e}")
            return []

    async def get_te_podria_gustar_section(
        self,
        user_id: str,
        user_location: Optional[tuple],
        branch_ids: Set[str],
        limit: int = 10,
        radius_km: Optional[float] = None,
        all_products: Optional[List[Any]] = None,
    ) -> List[ScoredFeedProduct]:
        """
        Section 8: Te Podría Gustar
        category affinity (40%) + branch affinity (20%) + novelty (15%)
        + proximity (15%) + recent popularity (10%)
        """
        products = [
            p
            for p in (all_products or [])
            if str(p.branchId) in branch_ids and getattr(p, "availability", False)
        ]
        if not products:
            return []

        user_profile, recent_popularity_scores = await asyncio.gather(
            self._build_para_ti_user_profile(user_id),
            self._build_recent_popularity_scores(days=30),
        )

        products, proximity_map = await self._prepare_products_with_proximity(
            products,
            user_location,
            radius_km=radius_km,
        )
        if not products:
            return []

        # Calculate scores
        scored_products = []
        for product in products:
            pid = str(product.id)
            category_id = str(product.categoryId) if getattr(product, "categoryId", None) else None

            # Skip explicit positives and highly consumed products; this section should explore adjacent items.
            if (
                pid in user_profile["favorite_products"]
                or pid in user_profile["cart_products"]
                or user_profile["product_intent"].get(pid, 0.0) >= 0.65
            ):
                continue

            category_affinity = (
                user_profile["category_affinity"].get(category_id, 0.0)
                if category_id
                else 0.0
            )
            branch_affinity = user_profile["branch_affinity"].get(str(product.branchId), 0.0)
            recent_intent = user_profile["product_intent"].get(pid, 0.0)
            novelty = max(0.0, 1.0 - recent_intent)
            proximity = proximity_map.get(pid, 0.0)
            recent_popularity = recent_popularity_scores.get(pid, 0.0)

            # Final score
            final_score = (
                category_affinity * self.GUSTAR_CATEGORY_AFFINITY
                + branch_affinity * self.GUSTAR_BRANCH_AFFINITY
                + novelty * self.GUSTAR_NOVELTY
                + proximity * self.GUSTAR_PROXIMITY
                + recent_popularity * self.GUSTAR_RECENT_POPULARITY
            )

            if final_score > 0:
                scored_products.append(
                    ScoredFeedProduct(
                        product=product,
                        score=final_score,
                        section_scores={
                            "category_affinity": category_affinity,
                            "branch_affinity": branch_affinity,
                            "novelty": novelty,
                            "recent_intent": recent_intent,
                            "proximity": proximity,
                            "recent_popularity": recent_popularity,
                        },
                    )
                )

        # Sort and limit
        self._sort_scored_products(scored_products)
        return scored_products[: self._candidate_limit(limit)]

    async def get_basado_busquedas_section(
        self,
        user_id: str,
        branch_ids: Set[str],
        limit: int = 10,
        all_products: Optional[List[Any]] = None,
    ) -> List[ScoredFeedProduct]:
        """
        Section 4: Basado en tus Búsquedas
        search intent (45%) + category affinity (25%) + branch affinity (20%)
        + recent popularity (10%)
        """
        products = [
            p
            for p in (all_products or [])
            if str(p.branchId) in branch_ids and getattr(p, "availability", False)
        ]
        if not products:
            return []

        search_clicks, user_profile, recent_popularity_scores = await asyncio.gather(
            searches_repo.get_user_click_preferences(user_id),
            self._build_para_ti_user_profile(user_id),
            self._build_recent_popularity_scores(days=30),
        )

        # Calculate scores
        scored_products = []
        for product in products:
            pid = str(product.id)
            category_id = (
                str(product.categoryId) if getattr(product, "categoryId", None) else None
            )

            clicked = search_clicks.get(pid, 0.0)
            category_affinity = (
                user_profile["category_affinity"].get(category_id, 0.0)
                if category_id
                else 0.0
            )
            branch_affinity = user_profile["branch_affinity"].get(
                str(product.branchId), 0.0
            )
            recent_popularity = recent_popularity_scores.get(pid, 0.0)

            final_score = (
                clicked * self.BUSQUEDAS_SEARCH_INTENT
                + category_affinity * self.BUSQUEDAS_CATEGORY_AFFINITY
                + branch_affinity * self.BUSQUEDAS_BRANCH_AFFINITY
                + recent_popularity * self.BUSQUEDAS_RECENT_POPULARITY
            )

            # Keep this section anchored to search-driven affinity, not just global popularity.
            if clicked > 0 or category_affinity > 0 or branch_affinity > 0:
                scored_products.append(
                    ScoredFeedProduct(
                        product=product,
                        score=final_score,
                        section_scores={
                            "clicked_in_searches": clicked,
                            "category_affinity": category_affinity,
                            "branch_affinity": branch_affinity,
                            "recent_popularity": recent_popularity,
                        },
                    )
                )

        # Sort and limit
        self._sort_scored_products(scored_products)
        return scored_products[: self._candidate_limit(limit)]

    async def get_pide_de_nuevo_section(
        self,
        user_id: str,
        user_location: Optional[tuple],
        branch_ids: Set[str],
        limit: int = 10,
        radius_km: Optional[float] = None,
        all_products: Optional[List[Any]] = None,
    ) -> List[ScoredFeedProduct]:
        """
        Section: Pide de Nuevo
        Products the user has previously ordered, ranked by recency (55%) + frequency (35%)
        + proximity (10%). Only shows available products still in the catalog.
        """
        orders, _ = await orders_repo.get_by_customer(
            user_id, status=None, limit=50
        )
        if not orders:
            return []

        product_signals: Dict[str, Dict[str, Any]] = {}
        for order in orders:
            order_time = getattr(order, "completedAt", None) or getattr(order, "createdAt", None)
            for item in order.items:
                if item.itemType != "product":
                    continue
                pid = str(item.itemId)
                if pid not in product_signals:
                    product_signals[pid] = {"latest_at": order_time, "count": 0}
                else:
                    if order_time and (
                        product_signals[pid]["latest_at"] is None
                        or order_time > product_signals[pid]["latest_at"]
                    ):
                        product_signals[pid]["latest_at"] = order_time
                product_signals[pid]["count"] += 1

        if not product_signals:
            return []

        max_count = max(sig["count"] for sig in product_signals.values())
        ordered_ids = set(product_signals.keys())

        products = [
            p
            for p in (all_products or [])
            if (
                str(p.id) in ordered_ids
                and str(p.branchId) in branch_ids
                and getattr(p, "availability", False)
            )
        ]
        if not products:
            return []

        products, proximity_map = await self._prepare_products_with_proximity(
            products, user_location, radius_km=radius_km
        )
        if not products:
            return []

        scored_products = []
        for product in products:
            pid = str(product.id)
            signal = product_signals[pid]
            recency = self._decay_factor(signal["latest_at"], half_life_days=30.0)
            frequency = signal["count"] / max_count
            proximity = proximity_map.get(pid, 0.0)

            final_score = (
                recency * self.PIDE_NUEVO_RECENCY
                + frequency * self.PIDE_NUEVO_FREQUENCY
                + proximity * self.PIDE_NUEVO_PROXIMITY
            )

            scored_products.append(
                ScoredFeedProduct(
                    product=product,
                    score=final_score,
                    section_scores={
                        "recency": recency,
                        "frequency": frequency,
                        "proximity": proximity,
                    },
                )
            )

        self._sort_scored_products(scored_products)
        return scored_products[: self._candidate_limit(limit)]

    async def get_hora_del_dia_section(
        self,
        user_location: Optional[tuple],
        branch_ids: Set[str],
        limit: int = 10,
        radius_km: Optional[float] = None,
        all_products: Optional[List[Any]] = None,
    ) -> List[ScoredFeedProduct]:
        """
        Section: Hora del Día
        Available products ranked by last-24h activity (60%) + proximity (30%)
        + freshness (10%). Title is time-contextual (see get_meal_context).
        """
        products = [
            p
            for p in (all_products or [])
            if str(p.branchId) in branch_ids and getattr(p, "availability", False)
        ]
        if not products:
            return []

        recent_popularity, (products, proximity_map) = await asyncio.gather(
            self._build_recent_popularity_scores(days=1),
            self._prepare_products_with_proximity(products, user_location, radius_km=radius_km),
        )
        if not products:
            return []

        freshness_scores = products_repo.calculate_freshness_scores(products)

        scored_products = []
        for product in products:
            pid = str(product.id)
            recent_pop = recent_popularity.get(pid, 0.0)
            proximity = proximity_map.get(pid, 0.0)
            freshness = freshness_scores.get(pid, 0.0)

            final_score = (
                recent_pop * self.HORA_DIA_RECENT_POPULARITY
                + proximity * self.HORA_DIA_PROXIMITY
                + freshness * self.HORA_DIA_FRESHNESS
            )

            scored_products.append(
                ScoredFeedProduct(
                    product=product,
                    score=final_score,
                    section_scores={
                        "recent_popularity_24h": recent_pop,
                        "proximity": proximity,
                        "freshness": freshness,
                    },
                )
            )

        self._sort_scored_products(scored_products)
        return scored_products[: self._candidate_limit(limit)]
