"""GraphQL query resolvers for Business entity."""

import secrets
from datetime import datetime
from typing import List, Optional

import strawberry
from strawberry.types import Info

from core.config import settings
from repositories import branches_repo, businesses_repo, searches_repo
from repositories.orders_repository import orders_repo
from schema.branches.types import BranchTipo, BranchType, CoordinatesType
from services.orders.utils import compute_fee_recommendation
from utils.graphql_auth import apply_optional_jwt, require_auth
from utils.serialization import to_strawberry_dict
from utils.s3 import get_public_image_variant_url, get_public_url

from .types import BusinessType, DeliveryFeeRecommendationType


@strawberry.type
class BusinessWithBranchesType:
    """Business type with nested branches and access metadata."""

    id: str
    name: str
    ownerId: str
    globalRating: float
    avatar: Optional[str]
    description: Optional[str]
    tags: Optional[List[str]]
    isActive: bool
    approvalStatus: str
    rejectionReason: Optional[str]
    approvedAt: Optional[datetime]
    rejectedAt: Optional[datetime]
    createdAt: datetime
    branches: List[BranchType]
    isOwner: bool  # True if user is the owner, False if invited
    role: str  # "owner", "manager", or "employee"
    # Mismo campo que BusinessType.predefinedDeliveryFee: la app de negocios lo
    # pide en el fragment BusinessRoleFields. Si falta aquí, la query entera
    # falla en validación y la app no puede cargar sus negocios.
    predefinedDeliveryFee: Optional[float] = None

    @strawberry.field(description="Presigned URL for the business avatar")
    def avatar_url(self) -> Optional[str]:
        if self.avatar:
            return get_public_url(self.avatar)
        return None

    @strawberry.field(
        description="Presigned URL for low quality business avatar (with fallback to original)"
    )
    def avatar_url_baja(self) -> Optional[str]:
        if self.avatar:
            return get_public_image_variant_url(self.avatar, "avatar_baja")
        return None

    @strawberry.field(
        description="Presigned URL for high quality business avatar (with fallback to original)"
    )
    def avatar_url_alta(self) -> Optional[str]:
        if self.avatar:
            return get_public_image_variant_url(self.avatar, "avatar_alta")
        return None


@strawberry.type
class BusinessQuery:
    @strawberry.field(description="Lista de negocios (query pública/admin)")
    async def businesses(
        self, info: Info, ownerId: Optional[str] = None, jwt: Optional[str] = None
    ) -> List[BusinessType]:
        """
        Public/admin query for businesses.
        For user-specific queries, use getMyBusinessesWithBranches instead.
        """
        apply_optional_jwt(jwt, info)

        if ownerId:
            businesses = await businesses_repo.get_by_owner(ownerId)
        else:
            businesses = await businesses_repo.get_all()

        result = []
        for b in businesses:
            data = to_strawberry_dict(b)
            data["id"] = str(b.id)
            data["ownerId"] = str(b.ownerId)
            result.append(BusinessType(**data))
        return result

    @strawberry.field(description="Obtener negocio por ID")
    async def business(
        self, info: Info, id: str, jwt: Optional[str] = None
    ) -> Optional[BusinessType]:
        apply_optional_jwt(jwt, info)
        business = await businesses_repo.get_by_id(id)
        if not business:
            return None
        data = to_strawberry_dict(business)
        data["id"] = str(business.id)
        data["ownerId"] = str(business.ownerId)
        return BusinessType(**data)

    @strawberry.field(description="Buscar negocios")
    async def search_businesses(
        self,
        info: Info,
        query: str,
        limit: int = 10,
        use_vector_search: bool = True,
        jwt: Optional[str] = None,
    ) -> List[BusinessType]:
        if limit is not None:
            limit = min(max(limit, 0), 200)  # tope: limit=100000 se aceptaba
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")

        # Save search to database if user is authenticated
        if user_id:
            await searches_repo.create_search(user_id, query)

        if use_vector_search:
            # Use vector search
            from services.discovery.vector_search_service import VectorSearchService

            vector_service = VectorSearchService()
            business_ids = await vector_service.search_businesses(query, limit=limit)

            # Fetch businesses by IDs maintaining order
            businesses = []
            for business_id in business_ids:
                business = await businesses_repo.get_by_id(business_id)
                if business:
                    businesses.append(business)

            result = []
            for b in businesses:
                data = to_strawberry_dict(b)
                data["id"] = str(b.id)
                data["ownerId"] = str(b.ownerId)
                result.append(BusinessType(**data))
            return result
        else:
            # Use traditional text search
            businesses = await businesses_repo.search(query)
            result = []
            for b in businesses:
                data = to_strawberry_dict(b)
                data["id"] = str(b.id)
                data["ownerId"] = str(b.ownerId)
                result.append(BusinessType(**data))
            return result

    @strawberry.field(
        description="Obtener todos mis negocios con sucursales (propios + compartidos)"
    )
    async def get_my_businesses_with_branches(
        self, info: Info, jwt: str
    ) -> List[BusinessWithBranchesType]:
        """
        Get all businesses accessible by the authenticated user with their branches.

        Includes:
        - Businesses owned by the user (ownerId = user_id)
        - Businesses with active shared access (via invitations)

        Returns branches filtered by access level:
        - Owners: All branches
        - Business access: All branches
        - Branch managers: Only their assigned branches

        This is the main query for the frontend to display businesses and branches.
        """
        apply_optional_jwt(jwt, info)
        user_id = info.context.get("user_id")

        if not user_id:
            raise Exception("Usuario no autenticado")

        from datetime import datetime

        from repositories import business_access_repo

        # 1. Get businesses owned by the user
        owned_businesses = await businesses_repo.get_by_owner(user_id)
        owned_business_ids = {b.id for b in owned_businesses}

        # 2. Get businesses with active shared access
        accesses = await business_access_repo.get_active_by_user(user_id)

        # Filter out expired accesses
        now = datetime.utcnow()
        active_accesses = [
            a
            for a in accesses
            if a.isActive and (a.expiresAt is None or a.expiresAt > now)
        ]

        # Get business IDs from active accesses
        shared_business_ids = [a.businessId for a in active_accesses]

        # Fetch shared businesses
        shared_businesses = []
        if shared_business_ids:
            shared_businesses = await businesses_repo.get_by_ids(shared_business_ids)

        # 3. Combine all businesses
        all_businesses = list(owned_businesses)
        for b in shared_businesses:
            if b.id not in owned_business_ids:
                all_businesses.append(b)

        if not all_businesses:
            return []

        # 4. Get all branches for these businesses
        business_ids = [b.id for b in all_businesses]
        all_branches = await branches_repo.get_by_business_ids(business_ids)

        # 5. Filter branches by access level and group by businessId
        branches_by_business = {}
        for branch in all_branches:
            business_id = branch.businessId

            # Determine if user has access to this branch
            has_access = False

            # Owner has access to all branches
            if business_id in owned_business_ids:
                has_access = True
            # Business access grants access to all branches
            elif business_id in shared_business_ids:
                has_access = True
            # Branch manager has access only to their branches
            elif user_id in branch.managerIds:
                has_access = True

            if has_access:
                if business_id not in branches_by_business:
                    branches_by_business[business_id] = []

                # Convert branch to BranchType
                from schema.branches.utils import branch_to_dict

                branch_type = BranchType(**branch_to_dict(branch))
                branches_by_business[business_id].append(branch_type)

        # 6. Build response with metadata
        result = []
        for business in all_businesses:
            is_owner = business.id in owned_business_ids

            # Determine role
            if is_owner:
                role = "owner"
            elif business.id in shared_business_ids:
                role = "manager"  # Business-level access
            else:
                role = "employee"  # Branch-level access only

            branches = branches_by_business.get(business.id, [])

            result.append(
                BusinessWithBranchesType(
                    id=str(business.id),
                    name=business.name,
                    ownerId=str(business.ownerId),
                    globalRating=business.globalRating,
                    avatar=business.avatar,
                    description=business.description,
                    tags=business.tags,
                    isActive=business.isActive,
                    approvalStatus=business.approvalStatus,
                    rejectionReason=business.rejectionReason,
                    approvedAt=business.approvedAt,
                    rejectedAt=business.rejectedAt,
                    createdAt=business.createdAt,
                    predefinedDeliveryFee=business.predefinedDeliveryFee,
                    branches=branches,
                    isOwner=is_owner,
                    role=role,
                )
            )

        return result

    @strawberry.field(description="[Admin] Listar negocios por estado de aprobación")
    async def admin_businesses_by_status(
        self,
        info: Info,
        admin_key: str,
        approval_status: str = "pending",
    ) -> List[BusinessType]:
        """
        Admin query: devuelve negocios filtrados por approvalStatus.
        Requiere admin_key válida.
        """
        key = settings.admin_api_key
        # Comparación en tiempo constante (en bytes: compare_digest falla con str no ASCII)
        if not key or not secrets.compare_digest(admin_key.encode(), key.encode()):
            raise Exception("No autorizado")

        businesses = await businesses_repo.get_by_approval_status(approval_status)
        result = []
        for b in businesses:
            data = to_strawberry_dict(b)
            data["id"] = str(b.id)
            data["ownerId"] = str(b.ownerId)
            result.append(BusinessType(**data))
        return result

    @strawberry.field(
        description=(
            "Tarifa de envío sugerida para un negocio, basada en sus propias "
            "tarifas reales recientes (mediana de las últimas órdenes entregadas). "
            "Solo informativa — nunca sustituye el cálculo real por zona."
        )
    )
    async def delivery_fee_recommendation(
        self, info: Info, business_id: str, jwt: str
    ) -> DeliveryFeeRecommendationType:
        user_id = require_auth(jwt, info)

        business = await businesses_repo.get_by_id(business_id)
        if not business:
            raise Exception("Negocio no encontrado")
        if str(business.ownerId) != user_id:
            raise Exception("No autorizado para ver este negocio")

        recent = await orders_repo.get_recent_delivery_fees(business_id)
        recommendation = compute_fee_recommendation(recent["fees"])

        return DeliveryFeeRecommendationType(
            recommendedFee=recommendation["recommendedFee"],
            sampleSize=recommendation["sampleSize"],
            confidence=recommendation["confidence"],
            oldestUsed=recent["oldestUsed"],
            newestUsed=recent["newestUsed"],
        )
