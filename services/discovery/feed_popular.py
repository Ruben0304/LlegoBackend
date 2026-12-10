"""Secciones del feed por popularidad, cercanía y novedad."""

import asyncio
from typing import Any, List, Optional, Set
from repositories import (
    branch_likes_repo,
    favorites_cart_repo,
    products_repo,
    searches_repo,
)

from services.discovery.feed_models import ScoredFeedProduct


class FeedPopularMixin:
    """Secciones del feed por popularidad, cercanía y novedad."""

    async def get_populares_cerca_section(
        self,
        user_location: Optional[tuple],
        branch_ids: Set[str],
        limit: int = 10,
        radius_km: Optional[float] = None,
        all_products: Optional[List[Any]] = None,
    ) -> List[ScoredFeedProduct]:
        """
        Section 2: Populares Cerca de Ti
        popularity (50%) + proximity (40%) + freshness (10%)
        """
        products = [p for p in (all_products or []) if str(p.branchId) in branch_ids]
        if not products:
            return []

        # Get signals in parallel
        popularity_favorites, popularity_cart = await asyncio.gather(
            favorites_cart_repo.get_popularity_scores("favorite"),
            favorites_cart_repo.get_popularity_scores("cart"),
        )

        products, proximity_map = await self._prepare_products_with_proximity(
            products,
            user_location,
            radius_km=radius_km,
        )
        if not products:
            return []

        freshness_scores = products_repo.calculate_freshness_scores(products)

        # Calculate scores
        scored_products = []
        for product in products:
            pid = str(product.id)

            # Popularity
            pop_fav = popularity_favorites.get(pid, 0.0)
            pop_cart = popularity_cart.get(pid, 0.0)
            popularity = pop_fav * 0.6 + pop_cart * 0.4

            # Proximity
            proximity = proximity_map.get(pid, 0.0)

            # Freshness
            freshness = freshness_scores.get(pid, 0.0)

            # Final score
            final_score = (
                popularity * self.POPULARES_POPULARITY
                + proximity * self.POPULARES_PROXIMITY
                + freshness * self.POPULARES_FRESHNESS
            )

            scored_products.append(
                ScoredFeedProduct(
                    product=product,
                    score=final_score,
                    section_scores={
                        "popularity": popularity,
                        "proximity": proximity,
                        "freshness": freshness,
                    },
                )
            )

        # Sort and limit
        self._sort_scored_products(scored_products)
        return scored_products[: self._candidate_limit(limit)]

    async def get_trending_section(
        self,
        user_location: Optional[tuple],
        branch_ids: Set[str],
        limit: int = 10,
        days: int = 7,
        radius_km: Optional[float] = None,
        all_products: Optional[List[Any]] = None,
    ) -> List[ScoredFeedProduct]:
        """
        Section 3: Trending Ahora
        recent_clicks (40%) + recent_favorites (30%) + recent_cart (20%) + proximity (10%)
        """
        products = [p for p in (all_products or []) if str(p.branchId) in branch_ids]
        if not products:
            return []

        # Get recent activity in parallel
        recent_clicks_data, recent_favorites, recent_cart = await asyncio.gather(
            searches_repo.get_recent_activity(days),
            favorites_cart_repo.get_recent_activity("favorite", days),
            favorites_cart_repo.get_recent_activity("cart", days),
        )

        # Normalize recent clicks
        recent_clicks = {}
        if recent_clicks_data:
            max_clicks = max(data["clicks"] for data in recent_clicks_data.values())
            if max_clicks > 0:
                recent_clicks = {
                    pid: data["clicks"] / max_clicks
                    for pid, data in recent_clicks_data.items()
                }

        # Normalize recent favorites
        if recent_favorites:
            max_fav = max(recent_favorites.values())
            if max_fav > 0:
                recent_favorites = {
                    pid: count / max_fav for pid, count in recent_favorites.items()
                }

        # Normalize recent cart
        if recent_cart:
            max_cart = max(recent_cart.values())
            if max_cart > 0:
                recent_cart = {
                    pid: count / max_cart for pid, count in recent_cart.items()
                }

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

            clicks = recent_clicks.get(pid, 0.0)
            favorites = recent_favorites.get(pid, 0.0)
            cart = recent_cart.get(pid, 0.0)
            proximity = proximity_map.get(pid, 0.0)

            # Final score
            final_score = (
                clicks * self.TRENDING_CLICKS
                + favorites * self.TRENDING_FAVORITES
                + cart * self.TRENDING_CART
                + proximity * self.TRENDING_PROXIMITY
            )

            scored_products.append(
                ScoredFeedProduct(
                    product=product,
                    score=final_score,
                    section_scores={
                        "recent_clicks": clicks,
                        "recent_favorites": favorites,
                        "recent_cart": cart,
                        "proximity": proximity,
                    },
                )
            )

        # Sort and limit
        self._sort_scored_products(scored_products)
        return scored_products[: self._candidate_limit(limit)]

    async def get_nuevos_lugares_favoritos_section(
        self,
        user_id: str,
        branch_ids: Set[str],
        limit: int = 10,
        days: int = 30,
        all_products: Optional[List[Any]] = None,
    ) -> List[ScoredFeedProduct]:
        """
        Section 5: Nuevos en tus Lugares Favoritos
        branch_affinity (50%) + freshness (30%) + popularity (20%)
        """
        # Get user's liked branches, intersected with the tipo filter
        liked_branches = await branch_likes_repo.get_user_preferences(user_id)
        liked_branches = [b for b in liked_branches if str(b) in branch_ids]

        if not liked_branches:
            return []

        liked_branches_set = {str(b) for b in liked_branches}
        branch_products = [
            p for p in (all_products or []) if str(p.branchId) in liked_branches_set
        ]

        if not branch_products:
            return []

        # Get signals in parallel
        branch_popularity, popularity_favorites, popularity_cart = await asyncio.gather(
            branch_likes_repo.get_popularity_scores(),
            favorites_cart_repo.get_popularity_scores("favorite"),
            favorites_cart_repo.get_popularity_scores("cart"),
        )

        freshness_scores = products_repo.calculate_freshness_scores(branch_products)

        # Calculate scores
        scored_products = []
        for product in branch_products:
            pid = str(product.id)

            # Branch affinity (how popular is this branch)
            branch_affinity = branch_popularity.get(str(product.branchId), 0.5)

            # Freshness
            freshness = freshness_scores.get(pid, 0.0)

            # Popularity
            pop_fav = popularity_favorites.get(pid, 0.0)
            pop_cart = popularity_cart.get(pid, 0.0)
            popularity = pop_fav * 0.6 + pop_cart * 0.4

            # Final score
            final_score = (
                branch_affinity * self.NUEVOS_BRANCH_AFFINITY
                + freshness * self.NUEVOS_FRESHNESS
                + popularity * self.NUEVOS_POPULARITY
            )

            scored_products.append(
                ScoredFeedProduct(
                    product=product,
                    score=final_score,
                    section_scores={
                        "branch_affinity": branch_affinity,
                        "freshness": freshness,
                        "popularity": popularity,
                    },
                )
            )

        # Sort and limit
        scored_products.sort(key=lambda x: x.score, reverse=True)
        return scored_products[: self._candidate_limit(limit)]

    async def get_mas_favoriteados_section(
        self,
        user_location: Optional[tuple],
        branch_ids: Set[str],
        limit: int = 10,
        radius_km: Optional[float] = None,
        all_products: Optional[List[Any]] = None,
    ) -> List[ScoredFeedProduct]:
        """
        Section 6: Los Más Favoriteados
        favorites_count (60%) + cart_count (25%) + proximity (15%)
        """
        products = [p for p in (all_products or []) if str(p.branchId) in branch_ids]
        if not products:
            return []

        # Get signals in parallel
        popularity_favorites, popularity_cart = await asyncio.gather(
            favorites_cart_repo.get_popularity_scores("favorite"),
            favorites_cart_repo.get_popularity_scores("cart"),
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

            favorites = popularity_favorites.get(pid, 0.0)
            cart = popularity_cart.get(pid, 0.0)
            proximity = proximity_map.get(pid, 0.0)

            # Final score
            final_score = (
                favorites * self.FAVORITEADOS_FAVORITES
                + cart * self.FAVORITEADOS_CART
                + proximity * self.FAVORITEADOS_PROXIMITY
            )

            scored_products.append(
                ScoredFeedProduct(
                    product=product,
                    score=final_score,
                    section_scores={
                        "favorites": favorites,
                        "cart": cart,
                        "proximity": proximity,
                    },
                )
            )

        # Sort and limit
        self._sort_scored_products(scored_products)
        return scored_products[: self._candidate_limit(limit)]

    async def get_cerca_de_ti_section(
        self,
        user_location: tuple,
        branch_ids: Set[str],
        limit: int = 10,
        radius_km: Optional[float] = None,
        all_products: Optional[List[Any]] = None,
    ) -> List[ScoredFeedProduct]:
        """
        Section 7: Cerca de Ti
        proximity (70%) + availability (20%) + popularity (10%)
        """
        # Filter to available products from the pre-fetched list
        products = [
            p
            for p in (all_products or [])
            if str(p.branchId) in branch_ids and getattr(p, "availability", False)
        ]
        if not products:
            return []

        popularity_favorites, popularity_cart = await asyncio.gather(
            favorites_cart_repo.get_popularity_scores("favorite"),
            favorites_cart_repo.get_popularity_scores("cart"),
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

            proximity = proximity_map.get(pid, 0.0)
            availability = 1.0 if product.availability else 0.0

            pop_fav = popularity_favorites.get(pid, 0.0)
            pop_cart = popularity_cart.get(pid, 0.0)
            popularity = pop_fav * 0.6 + pop_cart * 0.4

            # Final score
            final_score = (
                proximity * self.CERCA_PROXIMITY
                + availability * self.CERCA_AVAILABILITY
                + popularity * self.CERCA_POPULARITY
            )

            scored_products.append(
                ScoredFeedProduct(
                    product=product,
                    score=final_score,
                    section_scores={
                        "proximity": proximity,
                        "availability": availability,
                        "popularity": popularity,
                    },
                )
            )

        # Sort and limit
        self._sort_scored_products(scored_products)
        return scored_products[: self._candidate_limit(limit)]

    async def get_explorar_section(
        self,
        all_products: List[Any],
        seen_ids: Set[str],
        page: int = 0,
        limit: int = 20,
        user_location: Optional[tuple] = None,
        radius_km: Optional[float] = None,
    ) -> List[ScoredFeedProduct]:
        """Catch-all section: remaining products not shown elsewhere, scored by popularity + freshness + proximity."""
        remaining = [
            p for p in all_products
            if str(p.id) not in seen_ids and getattr(p, "availability", False)
        ]
        # Fallback: if every product was already shown in other sections, show all of them.
        if not remaining:
            remaining = [p for p in all_products if getattr(p, "availability", False)]
        if not remaining:
            return []

        recent_popularity, (remaining, proximity_map) = await asyncio.gather(
            self._build_recent_popularity_scores(days=7),
            self._prepare_products_with_proximity(remaining, user_location, radius_km=radius_km),
        )
        if not remaining:
            return []

        freshness_scores = products_repo.calculate_freshness_scores(remaining)

        scored: List[ScoredFeedProduct] = []
        for product in remaining:
            pid = str(product.id)
            pop = recent_popularity.get(pid, 0.0)
            fresh = freshness_scores.get(pid, 0.0)
            prox = proximity_map.get(pid, 0.0)
            scored.append(
                ScoredFeedProduct(
                    product=product,
                    score=pop * 0.50 + fresh * 0.30 + prox * 0.20,
                    section_scores={"recent_popularity": pop, "freshness": fresh, "proximity": prox},
                )
            )

        self._sort_scored_products(scored)
        offset = page * limit
        # Return limit+1 so the caller can detect whether more pages exist
        return scored[offset: offset + limit + 1]
