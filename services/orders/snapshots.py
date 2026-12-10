"""Instantáneas de líneas y combos del pedido."""

import logging
from typing import Any, Dict, List, Optional
from domain.orders import (
    OrderItem,
)
from repositories import (
    combos_repo,
    products_repo,
    showcases_repo,
)
from utils.dinero import importe_linea, redondear

from services.orders.common import *  # noqa: F401,F403

logger = logging.getLogger(__name__)


class OrderSnapshotMixin:
    """Instantáneas de líneas y combos del pedido."""

    async def _build_combo_selection_snapshot(
        self,
        combo: Any,
        combo_selections: List[dict],
        branch_id: str,
        order_currency: str,
        exchange_rate: Optional[float],
        fulfillment_type: str = "DELIVERY",
    ) -> tuple[list[Any], list[Any], bool, float, float, str, float]:
        """Build validated combo selection snapshot and prices for one combo unit."""
        selection_map: Dict[str, dict] = {}
        for slot_selection in combo_selections or []:
            slot_id = str(slot_selection.get("slotId") or "").strip()
            if not slot_id:
                raise ValueError("Cada selección de combo debe incluir slotId")
            if slot_id in selection_map:
                raise ValueError(f"Slot duplicado en selección de combo: {slot_id}")
            selection_map[slot_id] = slot_selection

        combo_slots = list(combo.slots or [])
        combo_slot_ids = {str(slot.id) for slot in combo_slots}
        unknown_slots = set(selection_map.keys()) - combo_slot_ids
        if unknown_slots:
            raise ValueError(
                f"Hay slots inválidos en la selección del combo: {sorted(unknown_slots)}"
            )

        combo_currency = self._normalize_currency(
            getattr(combo, "currency", None), fallback=order_currency
        )
        product_cache: Dict[str, Any] = {}
        selection_snapshots = []
        preview_products = []
        preview_product_ids = set()
        base_unit_total = 0.0

        def add_preview_product(product: Any) -> None:
            product_id = str(product.id)
            if product_id in preview_product_ids or len(preview_products) >= 4:
                return
            preview_product_ids.add(product_id)
            preview_products.append(
                {
                    "productId": product_id,
                    "name": product.name,
                    "imageUrl": getattr(product, "image", None),
                }
            )

        for slot in combo_slots:
            slot_id = str(slot.id)
            slot_is_free = bool(getattr(slot, "isFree", False))
            provided_selection = selection_map.get(slot_id)

            if provided_selection:
                selected_options_input = provided_selection.get("selectedOptions") or []
            else:
                selected_options_input = []
                if slot.minSelections > 0:
                    defaults = [opt for opt in slot.options if opt.isDefault]
                    if not defaults:
                        defaults = list(slot.options)
                    if not defaults:
                        raise ValueError(f"El slot '{slot.name}' no tiene opciones")

                    required_count = max(int(slot.minSelections or 0), 1)
                    for idx in range(required_count):
                        default_option = defaults[idx % len(defaults)]
                        selected_options_input.append(
                            {
                                "productId": str(default_option.productId),
                                "quantity": 1,
                                "modifiers": [],
                            }
                        )

            selected_count = 0
            selected_option_snapshots = []
            options_by_product_id = {
                str(option.productId): option for option in (slot.options or [])
            }

            for selected in selected_options_input:
                selected_product_id = str(selected.get("productId") or "").strip()
                if not selected_product_id:
                    raise ValueError(
                        f"Cada opción seleccionada del slot '{slot.name}' debe incluir productId"
                    )

                selected_quantity = int(selected.get("quantity") or 0)
                if selected_quantity <= 0:
                    raise ValueError(
                        f"La cantidad seleccionada en slot '{slot.name}' debe ser mayor que 0"
                    )

                selected_count += selected_quantity
                combo_option = options_by_product_id.get(selected_product_id)
                if not combo_option:
                    raise ValueError(
                        f"El producto {selected_product_id} no pertenece al slot '{slot.name}'"
                    )

                product = product_cache.get(selected_product_id)
                if not product:
                    product = await products_repo.get_by_id(selected_product_id)
                    if not product:
                        raise ValueError(
                            f"Producto {selected_product_id} no encontrado"
                        )
                    product_cache[selected_product_id] = product

                if not product.availability:
                    raise ValueError(f"Producto {product.name} no disponible")
                if not self._ids_equal(product.branchId, branch_id):
                    raise ValueError(
                        f"Producto {product.name} no pertenece a esta sucursal"
                    )
                if fulfillment_type == "PICKUP":
                    self._assert_pickup_item_eligible(
                        product, f"Producto {product.name}"
                    )
                add_preview_product(product)

                if slot_is_free:
                    product_price = 0.0
                    option_adjustment = 0.0
                else:
                    product_price = self._convert_amount(
                        amount=product.price,
                        from_currency=self._normalize_currency(
                            getattr(product, "currency", None), fallback=order_currency
                        ),
                        to_currency=order_currency,
                        exchange_rate=exchange_rate,
                    )
                    option_adjustment = self._convert_amount(
                        amount=combo_option.priceAdjustment,
                        from_currency=combo_currency,
                        to_currency=order_currency,
                        exchange_rate=exchange_rate,
                    )

                modifiers_input = selected.get("modifiers") or []
                available_modifiers = {
                    (modifier.name or "").strip().lower(): modifier
                    for modifier in (combo_option.availableModifiers or [])
                    if (modifier.name or "").strip()
                }
                modifier_snapshots = []
                modifiers_total = 0.0
                for mod in modifiers_input:
                    mod_name = str(mod.get("name") or "").strip()
                    if not mod_name:
                        raise ValueError(
                            f"Modifier inválido en el slot '{slot.name}' del combo"
                        )
                    matched_modifier = available_modifiers.get(mod_name.lower())
                    if not matched_modifier:
                        raise ValueError(
                            f"Modifier '{mod_name}' no permitido para '{product.name}'"
                        )

                    if slot_is_free:
                        mod_adjustment = 0.0
                    else:
                        mod_adjustment = self._convert_amount(
                            amount=matched_modifier.priceAdjustment,
                            from_currency=combo_currency,
                            to_currency=order_currency,
                            exchange_rate=exchange_rate,
                        )
                    modifiers_total += mod_adjustment
                    modifier_snapshots.append(
                        {
                            "name": matched_modifier.name,
                            "priceAdjustment": round(mod_adjustment, 2),
                        }
                    )

                base_option_total = (
                    product_price + option_adjustment + modifiers_total
                ) * selected_quantity
                base_unit_total += base_option_total

                selected_option_snapshots.append(
                    {
                        "productId": str(product.id),
                        "name": product.name,
                        "price": round(product_price, 2),
                        "quantity": selected_quantity,
                        "priceAdjustment": round(option_adjustment, 2),
                        "modifiers": modifier_snapshots,
                    }
                )

            if selected_count < int(slot.minSelections or 0):
                raise ValueError(
                    f"El slot '{slot.name}' requiere al menos {slot.minSelections} selección(es)"
                )
            if selected_count > int(slot.maxSelections or 0):
                raise ValueError(
                    f"El slot '{slot.name}' permite máximo {slot.maxSelections} selección(es)"
                )

            if selected_option_snapshots:
                selection_snapshots.append(
                    {
                        "slotId": slot_id,
                        "slotName": slot.name,
                        "selectedOptions": selected_option_snapshots,
                    }
                )

        has_gift = bool(getattr(combo, "giftOptions", []))

        if not preview_products:
            for slot in combo_slots:
                default_option = next(
                    (opt for opt in slot.options if opt.isDefault),
                    slot.options[0] if slot.options else None,
                )
                if not default_option:
                    continue

                default_product_id = str(default_option.productId)
                product = product_cache.get(default_product_id)
                if not product:
                    product = await products_repo.get_by_id(default_product_id)
                    if not product:
                        continue
                    product_cache[default_product_id] = product
                add_preview_product(product)
                if len(preview_products) >= 4:
                    break

        discount_type = str(getattr(combo, "discountType", "none") or "none").lower()
        discount_value_raw = float(getattr(combo, "discountValue", 0.0) or 0.0)
        discount_value_snapshot = discount_value_raw
        discount_amount = 0.0

        if discount_type == "percentage":
            if discount_value_raw < 0 or discount_value_raw > 100:
                raise ValueError(
                    f"El combo '{combo.name}' tiene descuento porcentual inválido"
                )
            discount_amount = base_unit_total * (discount_value_raw / 100)
        elif discount_type == "fixed":
            if discount_value_raw < 0:
                raise ValueError(
                    f"El combo '{combo.name}' tiene descuento fijo inválido"
                )
            discount_value_snapshot = self._convert_amount(
                amount=discount_value_raw,
                from_currency=combo_currency,
                to_currency=order_currency,
                exchange_rate=exchange_rate,
            )
            discount_amount = discount_value_snapshot
            discount_value_snapshot = redondear(discount_value_snapshot)
        else:
            discount_type = "none"
            discount_value_snapshot = 0.0

        final_unit_total = max(0.0, base_unit_total - discount_amount)
        return (
            selection_snapshots,
            preview_products,
            has_gift,
            redondear(base_unit_total),
            redondear(final_unit_total),
            discount_type,
            discount_value_snapshot,
        )

    @staticmethod
    def _assert_order_quantity_limit(items: List[dict]) -> None:
        """Suma de cantidades del pedido; el tope por ítem lo valida _build_order_item_snapshot."""
        total = sum(int(i.get("quantity") or 0) for i in items)
        if total > MAX_ORDER_QUANTITY:
            raise OrderValidationError(
                f"El pedido no puede pasar de {MAX_ORDER_QUANTITY} unidades en total",
                code="QUANTITY_LIMIT_EXCEEDED",
            )

    async def _build_order_item_snapshot(
        self,
        item: dict,
        branch_id: str,
        order_currency: str,
        exchange_rate: Optional[float],
        fulfillment_type: str = "DELIVERY",
    ) -> tuple[OrderItem, float]:
        """Build order item snapshot and line subtotal from raw input."""
        item_type = str(item.get("itemType") or "product").strip().lower()
        quantity = int(item.get("quantity") or 0)
        if quantity <= 0:
            raise ValueError("La cantidad de cada ítem debe ser mayor que 0")
        if quantity > MAX_ITEM_QUANTITY:
            raise OrderValidationError(
                f"La cantidad por ítem no puede pasar de {MAX_ITEM_QUANTITY} unidades",
                code="QUANTITY_LIMIT_EXCEEDED",
            )

        if item_type == "product":
            product_id = item.get("itemId") or item.get("productId")
            if not product_id:
                raise ValueError("productId es requerido para ítems de tipo product")

            product = await products_repo.get_by_id(product_id)
            if not product:
                raise ValueError(f"Producto {product_id} no encontrado")
            if not product.availability:
                raise ValueError(f"Producto {product.name} no disponible")
            if not self._ids_equal(product.branchId, branch_id):
                raise ValueError(
                    f"Producto {product.name} no pertenece a esta sucursal"
                )
            if fulfillment_type == "PICKUP":
                self._assert_pickup_item_eligible(product, f"Producto {product.name}")

            unit_price = self._convert_amount(
                amount=product.price,
                from_currency=self._normalize_currency(
                    getattr(product, "currency", None), fallback=order_currency
                ),
                to_currency=order_currency,
                exchange_rate=exchange_rate,
            )
            unit_price = redondear(unit_price)
            order_item = OrderItem(
                itemId=str(product.id),
                itemType="product",
                name=product.name,
                basePrice=unit_price,
                finalPrice=unit_price,
                quantity=quantity,
                imageUrl=product.image,
                wasModifiedByStore=False,
            )
            return order_item, importe_linea(unit_price, quantity)

        if item_type == "combo":
            combo_id = item.get("itemId") or item.get("comboId")
            if not combo_id:
                raise ValueError("comboId es requerido para ítems de tipo combo")

            combo = await combos_repo.get_by_id(combo_id)
            if not combo:
                raise ValueError(f"Combo {combo_id} no encontrado")
            if not combo.availability:
                raise ValueError(f"Combo {combo.name} no disponible")
            if not self._ids_equal(combo.branchId, branch_id):
                raise ValueError(f"El combo {combo.name} no pertenece a esta sucursal")
            if fulfillment_type == "PICKUP":
                self._assert_pickup_item_eligible(combo, f"Combo {combo.name}")

            combo_selections_input = item.get("comboSelections") or []
            (
                combo_selection_snapshots,
                preview_products,
                has_gift,
                base_unit_price,
                final_unit_price,
                discount_type,
                discount_value,
            ) = await self._build_combo_selection_snapshot(
                combo=combo,
                combo_selections=combo_selections_input,
                branch_id=branch_id,
                order_currency=order_currency,
                exchange_rate=exchange_rate,
                fulfillment_type=fulfillment_type,
            )

            image_path = combo.image
            if not image_path and preview_products:
                image_path = preview_products[0].get("imageUrl")

            order_item = OrderItem(
                itemId=str(combo.id),
                itemType="combo",
                name=combo.name,
                basePrice=base_unit_price,
                finalPrice=final_unit_price,
                quantity=quantity,
                imageUrl=image_path,
                wasModifiedByStore=False,
                comboSelections=combo_selection_snapshots,
                hasGift=has_gift,
                discountType=discount_type,
                discountValue=float(discount_value),
                previewProducts=preview_products,
            )
            return order_item, importe_linea(final_unit_price, quantity)

        if item_type == "showcase":
            showcase_id = item.get("itemId") or item.get("showcaseId")
            if not showcase_id:
                raise ValueError("showcaseId es requerido para ítems de tipo showcase")

            request_description = (item.get("description") or "").strip()
            if not request_description:
                raise ValueError(
                    "Para ítems de vitrina debes escribir una descripción de lo que deseas"
                )

            showcase = await showcases_repo.get_by_id(showcase_id)
            if not showcase:
                raise ValueError(f"Vitrina {showcase_id} no encontrada")
            if not showcase.isActive:
                raise ValueError(f"La vitrina {showcase.title} no está disponible")
            if not self._ids_equal(showcase.branchId, branch_id):
                raise ValueError("La vitrina no pertenece a esta sucursal")
            if fulfillment_type == "PICKUP":
                self._assert_pickup_item_eligible(showcase, f"Vitrina {showcase.title}")

            order_item = OrderItem(
                itemId=str(showcase.id),
                itemType="showcase",
                name=f"Pedido de vitrina: {showcase.title}",
                basePrice=0.0,
                finalPrice=0.0,
                quantity=quantity,
                imageUrl=showcase.image,
                requestDescription=request_description,
                wasModifiedByStore=False,
            )
            return order_item, 0.0

        raise ValueError(f"Tipo de ítem no soportado: {item_type}")
