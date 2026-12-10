"""Parchea un nombre de módulo en orders_service y en todas las piezas de services/orders/.

OrderService se reparte en mixins; un test que sustituía `orders_service.access_checker`
debe sustituirlo en cada módulo donde el nombre se usa."""

import importlib
import pkgutil

import services.orders as orders_pkg
import services.orders.service as orders_service


def patch_orders(monkeypatch, name, value):
    modulos = [orders_service] + [
        importlib.import_module(f"services.orders.{m.name}")
        for m in pkgutil.iter_modules(orders_pkg.__path__)
    ]
    for modulo in modulos:
        if hasattr(modulo, name):
            monkeypatch.setattr(modulo, name, value)
