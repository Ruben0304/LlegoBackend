"""scripts/informe_saldos_wallet.py: informe de solo lectura de saldos de wallet."""
import importlib.util
import os
import re
import uuid
from pathlib import Path

import pytest
from pymongo import MongoClient

SCRIPT = Path(__file__).parent.parent / "scripts" / "informe_saldos_wallet.py"
spec = importlib.util.spec_from_file_location("informe_saldos_wallet", SCRIPT)
informe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(informe)


def test_script_source_has_no_write_operations_nor_credentials():
    codigo = SCRIPT.read_text()
    escrituras = (
        r"insert_one|insert_many|update_one|update_many|replace_one|delete_one|delete_many|"
        r"bulk_write|find_one_and_|drop|create_index|rename|\$out|\$merge|\.save\(|\.remove\("
    )
    assert re.findall(escrituras, codigo) == []
    assert not re.search(r"mongodb(\+srv)?://", codigo)


def test_enmascarar_correo():
    assert informe.enmascarar_correo("rubian@dominio.com") == "r***@dominio.com"
    assert informe.enmascarar_correo("sin-arroba") is None
    assert informe.enmascarar_correo(None) is None


@pytest.fixture
def db():
    client = MongoClient(os.environ.get("MONGODB_URL", "mongodb://localhost:27017"), serverSelectionTimeoutMS=3000)
    base = client[f"informe_saldos_{uuid.uuid4().hex[:8]}"]
    yield base
    client.drop_database(base.name)
    client.close()


def test_informe_counts_sums_and_top(db):
    db.users.insert_many(
        [
            {"email": "ana@x.com", "wallet": {"local": 100.5, "usd": 0}},
            {"email": "bob@y.com", "wallet": {"local": 50, "usd": 3.25}},
            {"email": "cero@z.com", "wallet": {"local": 0, "usd": 0}, "walletStatus": "frozen"},
            {"email": "sin@wallet.com"},
        ]
    )
    db.branches.insert_one({"wallet": {"local": 10, "usd": 0}, "walletStatus": "closed"})
    db.platform.insert_one({"wallet": {"local": 0, "usd": 7}, "walletStatus": "active"})
    db.wallet_transactions.insert_many([{"type": "deposit"}, {"type": "deposit"}, {"type": "payment"}])

    r = informe.generar_informe(db)

    assert r["saldos"]["users"]["local"] == {"documentos": 2, "suma": 150.5}
    assert r["saldos"]["users"]["usd"] == {"documentos": 1, "suma": 3.25}
    assert r["saldos"]["branches"]["local"] == {"documentos": 1, "suma": 10.0}
    assert r["saldos"]["platform"]["usd"] == {"documentos": 1, "suma": 7.0}
    assert r["saldos"]["platform"]["local"] == {"documentos": 0, "suma": 0.0}
    assert [u["saldo"] for u in r["top_usuarios"]["local"]] == [100.5, 50.0]
    assert r["top_usuarios"]["local"][0]["correo"] == "a***@x.com"
    assert r["wallet_status_no_activo"] == {"users": 1, "branches": 1, "platform": 0}
    assert r["wallet_transactions_por_tipo"] == {"deposit": 2, "payment": 1}
    assert "ana@x.com" not in informe.formatear(r)


def test_top_is_limited_to_20(db):
    db.users.insert_many([{"email": f"u{i}@x.com", "wallet": {"local": i + 1, "usd": 0}} for i in range(25)])
    top = informe.generar_informe(db)["top_usuarios"]["local"]
    assert len(top) == 20 and top[0]["saldo"] == 25.0
