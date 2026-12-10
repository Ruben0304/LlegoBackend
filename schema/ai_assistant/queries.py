"""GraphQL query resolvers for AI Assistant."""

import re
from typing import List, Optional

import strawberry
from graphql import GraphQLError
from openai import APIError
from strawberry.types import Info

from repositories import (
    branches_repo,
    businesses_repo,
    draft_orders_repo,
    products_repo,
)
from schema.branches.types import BranchTipo, BranchType, BranchVehicle, CoordinatesType
from schema.businesses.types import BusinessType
from schema.products.types import ProductType
from services.ai_quota_service import ai_quota_service
from services.ai_rag_service import get_ai_rag_service
from services.vector_search_service import VectorSearchService
from utils.graphql_auth import require_auth
from utils.serialization import to_strawberry_dict
from utils.rate_limit import rate_limit_graphql

from .types import (
    AiAssistantChatInput,
    AiAssistantResponseType,
    AiChatError,
    AiChatErrorCode,
    AiChatQuotaInfo,
    AiChatResult,
    BranchSuggestionType,
    DraftOrderItemType,
    DraftOrderType,
    ProductSuggestionType,
    SemanticSearchBranchResult,
    SemanticSearchBusinessResult,
    SemanticSearchCollection,
    SemanticSearchProductResult,
    SemanticSearchResultType,
)


@strawberry.type
class AiAssistantQuery:
    @strawberry.field(
        description="Semantic vector search across products, branches, or businesses. Returns enriched results from Qdrant + MongoDB."
    )
    async def semantic_search(
        self,
        info: Info,
        query: str,
        collection: SemanticSearchCollection,
        limit: int = 10,
        jwt: Optional[str] = None,
    ) -> SemanticSearchResultType:
        """Perform semantic vector search and return full entity data."""
        if limit is not None:
            limit = min(max(limit, 0), 200)  # tope: limit=100000 se aceptaba
        require_auth(jwt, info)
        rate_limit_graphql(info, "search")

        collection_name = collection.value
        vector_search = VectorSearchService()

        print(f"\n{'=' * 80}")
        print(
            f"[SEMANTIC SEARCH] query='{query}', collection={collection_name}, limit={limit}"
        )

        try:
            if collection_name == "products":
                results = await vector_search.search_products(query=query, limit=limit)
                product_ids = [r.mongo_id for r in results]
                scores_map = {r.mongo_id: r.score for r in results}

                products_data = await products_repo.get_by_ids(product_ids)
                # Preserve Qdrant ordering
                products_by_id = {str(p.id): p for p in products_data}
                products_ordered = [
                    products_by_id[pid] for pid in product_ids if pid in products_by_id
                ]

                # Fetch branch info for enrichment
                branch_ids = list(set(str(p.branchId) for p in products_ordered))
                branches_data = (
                    await branches_repo.get_by_ids(branch_ids) if branch_ids else []
                )
                branches_map = {str(b.id): b for b in branches_data}

                product_results = []
                for product in products_ordered:
                    branch = branches_map.get(str(product.branchId))
                    product_results.append(
                        SemanticSearchProductResult(
                            score=scores_map.get(str(product.id), 0.0),
                            product=ProductType(**to_strawberry_dict(product)),
                            branch_name=branch.name if branch else None,
                            branch_avatar=branch.avatar if branch else None,
                            branch_address=branch.address if branch else None,
                            branch_phone=branch.phone if branch else None,
                        )
                    )

                print(f"[SEMANTIC SEARCH] Returning {len(product_results)} products")
                print(f"{'=' * 80}\n")
                return SemanticSearchResultType(
                    collection=collection_name,
                    total_results=len(product_results),
                    products=product_results,
                )

            elif collection_name == "branches":
                results = await vector_search.search_branches(query=query, limit=limit)
                branch_ids = [r.mongo_id for r in results]
                scores_map = {r.mongo_id: r.score for r in results}

                branches_data = await branches_repo.get_by_ids(branch_ids)
                branches_by_id = {str(b.id): b for b in branches_data}
                branches_ordered = [
                    branches_by_id[bid] for bid in branch_ids if bid in branches_by_id
                ]

                from schema.branches.utils import branch_to_dict

                branch_results = []
                for branch in branches_ordered:
                    branch_results.append(
                        SemanticSearchBranchResult(
                            score=scores_map.get(str(branch.id), 0.0),
                            branch=BranchType(**branch_to_dict(branch)),
                        )
                    )

                print(f"[SEMANTIC SEARCH] Returning {len(branch_results)} branches")
                print(f"{'=' * 80}\n")
                return SemanticSearchResultType(
                    collection=collection_name,
                    total_results=len(branch_results),
                    branches=branch_results,
                )

            elif collection_name == "businesses":
                results = await vector_search.search_businesses(
                    query=query, limit=limit
                )
                business_ids = [r.mongo_id for r in results]
                scores_map = {r.mongo_id: r.score for r in results}

                businesses_data = await businesses_repo.get_by_ids(business_ids)
                businesses_by_id = {str(b.id): b for b in businesses_data}
                businesses_ordered = [
                    businesses_by_id[bid]
                    for bid in business_ids
                    if bid in businesses_by_id
                ]

                business_results = []
                for biz in businesses_ordered:
                    business_results.append(
                        SemanticSearchBusinessResult(
                            score=scores_map.get(str(biz.id), 0.0),
                            business=BusinessType(**to_strawberry_dict(biz)),
                        )
                    )

                print(f"[SEMANTIC SEARCH] Returning {len(business_results)} businesses")
                print(f"{'=' * 80}\n")
                return SemanticSearchResultType(
                    collection=collection_name,
                    total_results=len(business_results),
                    businesses=business_results,
                )

            else:
                raise GraphQLError(
                    f"Collection '{collection_name}' not supported. Use: products, branches, businesses"
                )

        except GraphQLError:
            raise
        except Exception as e:
            print(f"[SEMANTIC SEARCH] ERROR: {e}")
            import traceback

            traceback.print_exc()
            print(f"{'=' * 80}\n")
            raise GraphQLError(f"Error en búsqueda semántica: {str(e)}")

    @strawberry.field(
        description="Send a message to the AI assistant and get a response with RAG. Use stream=true for GraphQL subscription streaming."
    )
    async def ai_chat(
        self, info: Info, input: AiAssistantChatInput, jwt: Optional[str] = None
    ) -> AiChatResult:
        """Send a message to the AI assistant with RAG support."""
        max_words = 30

        print(f"\n{'=' * 80}")
        print(f"[AI CHAT] Received message")
        print(f"[AI CHAT] Message: {input.message}")
        print(f"[AI CHAT] Stream mode: {input.stream}")

        try:
            # Authentication
            try:
                user_id = require_auth(jwt, info)
            except GraphQLError as e:
                print(f"[AI CHAT] Authentication failed: {e}")
                print(f"{'=' * 80}\n")
                return AiChatResult(
                    error=AiChatError(
                        code=AiChatErrorCode.AI_INVALID_REQUEST,
                        message="Autenticación requerida. Proporciona un JWT válido.",
                    )
                )

            print(f"[AI CHAT] User authenticated: {user_id}")

            # Rate limiting
            try:
                rate_limit_graphql(info, "graphql")
            except GraphQLError as e:
                print(f"[AI CHAT] Rate limit exceeded: {e}")
                print(f"{'=' * 80}\n")
                return AiChatResult(
                    error=AiChatError(
                        code=AiChatErrorCode.AI_RATE_LIMIT_EXCEEDED,
                        message="Demasiadas solicitudes. Por favor espera un momento.",
                        retry_after=60,  # Suggest retry after 60 seconds
                    )
                )

            # Message validation
            words_count = len(re.findall(r"\S+", input.message or ""))
            if words_count > max_words:
                print(
                    f"[AI CHAT] Message too long: {words_count} words (max: {max_words})"
                )
                print(f"{'=' * 80}\n")
                return AiChatResult(
                    error=AiChatError(
                        code=AiChatErrorCode.AI_MESSAGE_TOO_LONG,
                        message=f"El mensaje supera el máximo permitido de {max_words} palabras",
                        max_words=max_words,
                        words_count=words_count,
                    )
                )

            # Streaming mode check
            if input.stream:
                print(
                    f"[AI CHAT] Streaming mode requested but called via query (not subscription)"
                )
                print(f"{'=' * 80}\n")
                return AiChatResult(
                    error=AiChatError(
                        code=AiChatErrorCode.AI_INVALID_REQUEST,
                        message="Para usar streaming, debes usar la subscription 'aiChatStream' en lugar de la query 'aiChat'",
                    )
                )

            # Device ID and quota check
            request = (
                info.context.get("request") if isinstance(info.context, dict) else None
            )
            header_device_id = request.headers.get("x-device-id") if request else None
            device_id = input.device_id or header_device_id

            quota = await ai_quota_service.check_and_consume(
                user_id=user_id, device_id=device_id
            )
            if not quota.allowed:
                print(f"[AI CHAT] Quota exceeded: {quota.reason}")
                print(
                    f"[AI CHAT] Quota info: {quota.used}/{quota.limit} ({quota.source})"
                )
                print(f"{'=' * 80}\n")

                # Map error code to enum
                error_code_map = {
                    "AI_DEVICE_ID_REQUIRED": AiChatErrorCode.AI_DEVICE_ID_REQUIRED,
                    "AI_DAILY_DEVICE_QUOTA_EXCEEDED": AiChatErrorCode.AI_DAILY_DEVICE_QUOTA_EXCEEDED,
                    "AI_QUOTA_EXCEEDED": AiChatErrorCode.AI_QUOTA_EXCEEDED,
                    "AI_FREE_QUOTA_EXCEEDED": AiChatErrorCode.AI_FREE_QUOTA_EXCEEDED,
                }
                error_code = error_code_map.get(
                    quota.error_code, AiChatErrorCode.AI_QUOTA_EXCEEDED
                )

                return AiChatResult(
                    error=AiChatError(
                        code=error_code,
                        message=quota.reason or "Límite de consultas AI alcanzado",
                        quota=AiChatQuotaInfo(
                            source=quota.source,
                            limit=quota.limit,
                            used=quota.used,
                            remaining=quota.remaining,
                        ),
                        retry_after=86400
                        if "diario" in quota.source.lower()
                        or "daily" in quota.source.lower()
                        else None,
                    )
                )

            print(
                f"[AI CHAT] Quota consumed: source={quota.source}, used={quota.used}/{quota.limit}"
            )

            # Shared AI RAG service (built once, reused across requests)
            ai_service = get_ai_rag_service()

            # Process message with RAG
            response = await ai_service.send_message(
                message=input.message,
                session_id=user_id,  # Use user_id from JWT as session_id
            )

            print(f"[AI CHAT] Response from AI service:")
            print(f"[AI CHAT]   - response_type: {response.response_type}")
            print(f"[AI CHAT]   - ai_text: {response.ai_text}")
            print(
                f"[AI CHAT]   - suggested_products: {len(response.suggested_products)} items"
            )
            print(
                f"[AI CHAT]   - suggested_branches: {len(response.suggested_branches)} items"
            )
            print(f"[AI CHAT]   - draft_order: {response.draft_order}")
            print(f"[AI CHAT]   - missing_fields: {response.missing_fields}")
            print(f"[AI CHAT]   - confidence: {response.confidence}")

            # Convert suggested products to GraphQL types
            suggested_products = []
            print(
                f"[AI CHAT] Converting {len(response.suggested_products)} product suggestions..."
            )

            # Pre-fetch all branches needed for products
            product_ids = [s.product_id for s in response.suggested_products]
            products_data = await products_repo.get_by_ids(product_ids)
            products_map = {str(p.id): p for p in products_data}

            # Get unique branch IDs from products
            branch_ids = list(set([str(p.branchId) for p in products_data]))
            branches_map = {}
            if branch_ids:
                branches_data = await branches_repo.get_by_ids(branch_ids)
                branches_map = {str(b.id): b for b in branches_data}

            for i, suggestion in enumerate(response.suggested_products):
                print(
                    f"[AI CHAT]   Product {i + 1}: ID={suggestion.product_id}, reason={suggestion.reason}"
                )
                product = products_map.get(str(suggestion.product_id))
                if product:
                    print(
                        f"[AI CHAT]   Product found: {product.name} (${product.price})"
                    )
                    branch = branches_map.get(str(product.branchId))
                    suggested_products.append(
                        ProductSuggestionType(
                            product=ProductType(**to_strawberry_dict(product)),
                            reason=suggestion.reason,
                            branch_name=branch.name if branch else None,
                            branch_avatar=branch.avatar if branch else None,
                            branch_address=branch.address if branch else None,
                            branch_phone=branch.phone if branch else None,
                        )
                    )
                else:
                    print(f"[AI CHAT]   WARNING: Product not found in database!")

            # Convert suggested branches to GraphQL types
            suggested_branches = []
            print(
                f"[AI CHAT] Converting {len(response.suggested_branches)} branch suggestions..."
            )
            for i, suggestion in enumerate(response.suggested_branches):
                print(
                    f"[AI CHAT]   Branch {i + 1}: ID={suggestion.branch_id}, reason={suggestion.reason}"
                )
                branch = await branches_repo.get_by_id(suggestion.branch_id)
                if branch:
                    print(
                        f"[AI CHAT]   Branch found: {branch.name} at {branch.address}"
                    )
                    print(
                        f"[AI CHAT]   Branch coords: {branch.coordinates.model_dump()}"
                    )
                    print(f"[AI CHAT]   Branch tipos: {branch.tipos}")
                    # Convert branch to BranchType with proper coordinate handling
                    from schema.branches.utils import branch_to_dict

                    branch_type = BranchType(**branch_to_dict(branch))
                    suggested_branches.append(
                        BranchSuggestionType(
                            branch=branch_type, reason=suggestion.reason
                        )
                    )
                else:
                    print(f"[AI CHAT]   WARNING: Branch not found in database!")

            # Convert draft order if present
            draft_order = None
            if response.draft_order:
                print(
                    f"[AI CHAT] Draft order creation detected, fetching from database..."
                )
                # Fetch the created draft from database
                drafts = await draft_orders_repo.get_pending_by_session(user_id)
                print(
                    f"[AI CHAT] Found {len(drafts) if drafts else 0} pending drafts for user"
                )
                if drafts:
                    latest_draft = drafts[0]  # Most recent
                    print(f"[AI CHAT] Latest draft order:")
                    print(f"[AI CHAT]   - ID: {latest_draft.id}")
                    print(f"[AI CHAT]   - Branch: {latest_draft.branchId}")
                    print(f"[AI CHAT]   - Business: {latest_draft.businessId}")
                    print(f"[AI CHAT]   - Items: {len(latest_draft.items)} products")
                    print(f"[AI CHAT]   - Subtotal: ${latest_draft.subtotal}")
                    print(f"[AI CHAT]   - Delivery fee: ${latest_draft.deliveryFee}")
                    print(f"[AI CHAT]   - Total: ${latest_draft.total}")
                    print(
                        f"[AI CHAT]   - Delivery address: {latest_draft.deliveryAddress}"
                    )
                    print(
                        f"[AI CHAT]   - Payment method: {latest_draft.paymentMethodId}"
                    )
                    print(f"[AI CHAT]   - Status: {latest_draft.status}")

                    draft_order = DraftOrderType(
                        id=latest_draft.id,
                        session_id=latest_draft.sessionId,
                        customer_id=latest_draft.customerId,
                        branch_id=latest_draft.branchId,
                        business_id=latest_draft.businessId,
                        branch_avatar=latest_draft.branchAvatar,
                        items=[
                            DraftOrderItemType(
                                product_id=item.productId,
                                name=item.name,
                                price=item.price,
                                quantity=item.quantity,
                                image_url=item.imageUrl,
                            )
                            for item in latest_draft.items
                        ],
                        subtotal=latest_draft.subtotal,
                        delivery_fee=latest_draft.deliveryFee,
                        total=latest_draft.total,
                        currency=latest_draft.currency,
                        delivery_address=str(latest_draft.deliveryAddress)
                        if latest_draft.deliveryAddress
                        else None,
                        payment_method_id=latest_draft.paymentMethodId,
                        status=latest_draft.status,
                        created_at=latest_draft.createdAt,
                        expires_at=latest_draft.expiresAt,
                    )
                else:
                    print(
                        f"[AI CHAT]   WARNING: Draft order was supposed to be created but not found!"
                    )
            else:
                print(f"[AI CHAT] No draft order in response")

            # Return GraphQL response
            graphql_response = AiAssistantResponseType(
                response_type=response.response_type,
                ai_text=response.ai_text,
                suggested_products=suggested_products,
                suggested_branches=suggested_branches,
                draft_order=draft_order,
                missing_fields=response.missing_fields,
                confidence=response.confidence,
            )

            print(f"[AI CHAT] Final GraphQL response:")
            print(f"[AI CHAT]   - response_type: {graphql_response.response_type}")
            print(
                f"[AI CHAT]   - ai_text length: {len(graphql_response.ai_text)} chars"
            )
            print(
                f"[AI CHAT]   - suggested_products: {len(graphql_response.suggested_products)} items"
            )
            print(
                f"[AI CHAT]   - suggested_branches: {len(graphql_response.suggested_branches)} items"
            )
            print(
                f"[AI CHAT]   - draft_order present: {graphql_response.draft_order is not None}"
            )
            print(f"[AI CHAT]   - missing_fields: {graphql_response.missing_fields}")
            print(f"[AI CHAT]   - confidence: {graphql_response.confidence}")
            print(f"{'=' * 80}\n")

            return AiChatResult(success=graphql_response)

        except Exception as e:
            print(f"[AI CHAT] ERROR in AI chat: {e}")
            import traceback

            traceback.print_exc()
            print(f"{'=' * 80}\n")

            # Determine error type
            error_message = str(e)
            if isinstance(e, APIError) or "Connection error" in error_message or "API" in error_message:
                error_code = AiChatErrorCode.AI_SERVICE_ERROR
                user_message = "El servicio de IA no está disponible temporalmente. Intenta de nuevo en unos momentos."
            elif "timeout" in error_message.lower():
                error_code = AiChatErrorCode.AI_SERVICE_ERROR
                user_message = (
                    "La solicitud tardó demasiado. Por favor intenta de nuevo."
                )
            elif "database" in error_message.lower() or "mongo" in error_message.lower():
                error_code = AiChatErrorCode.AI_INTERNAL_ERROR
                user_message = "Error al procesar tu solicitud. Por favor intenta de nuevo."
            else:
                error_code = AiChatErrorCode.AI_INTERNAL_ERROR
                user_message = "Ocurrió un error inesperado. Por favor intenta de nuevo."

            return AiChatResult(
                error=AiChatError(
                    code=error_code,
                    message=user_message,
                )
            )
