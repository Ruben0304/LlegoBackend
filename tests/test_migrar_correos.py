"""Plan de la migración de correos a minúsculas: los choques no se tocan."""
from scripts.migrar_correos_minusculas import planificar


def test_cambia_los_que_tienen_mayusculas_y_aparta_los_choques():
    usuarios = [
        {"_id": 1, "email": "Ana@Correo.com"},
        {"_id": 2, "email": "luis@correo.com"},
        {"_id": 3, "email": "Pepe@correo.com"},
        {"_id": 4, "email": "pepe@correo.com"},
        {"_id": 5, "email": ""},
    ]

    cambios, choques = planificar(usuarios)

    assert cambios == [(1, "ana@correo.com")]
    assert choques == {"pepe@correo.com": ["3", "4"]}


def test_informe_no_escribe_y_migracion_exige_correo_original():
    import asyncio
    import os
    import sys
    from types import ModuleType, SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch
    from scripts.migrar_correos_minusculas import main

    users = MagicMock()
    users.find.return_value.to_list = AsyncMock(return_value=[{"_id": 1, "email": "Ana@Ejemplo.com"}])
    users.update_one = AsyncMock(return_value=SimpleNamespace(modified_count=1))
    client = MagicMock()
    client.__getitem__.return_value.__getitem__.return_value = users
    motor = ModuleType("motor")
    motor_async = ModuleType("motor.motor_asyncio")
    motor_async.AsyncIOMotorClient = MagicMock(return_value=client)
    with patch.dict(sys.modules, {"motor": motor, "motor.motor_asyncio": motor_async}), \
         patch.dict(os.environ, {"MONGODB_URL": "mongodb://localhost:27017", "MONGODB_DATABASE": "test"}):
        asyncio.run(main(False))
        users.update_one.assert_not_awaited()
        asyncio.run(main(True))
    users.update_one.assert_awaited_once_with(
        {"_id": 1, "email": "Ana@Ejemplo.com"}, {"$set": {"email": "ana@ejemplo.com"}}
    )
    assert client.create_index.call_count == 0
