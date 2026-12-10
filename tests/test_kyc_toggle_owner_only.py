"""#11: solo el dueño del negocio y los admin cambian la config de KYC de efectivo."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import schema.branches.mutations as bm
from schema.branches.inputs import UpdateBranchInput

OWNER = str(ObjectId())
MANAGER = str(ObjectId())
BUSINESS = ObjectId()
MENSAJE = "Solo el dueño del negocio o un admin puede cambiar la configuración de KYC de efectivo"


def _branch():
    return SimpleNamespace(
        businessId=BUSINESS,
        accounts=[],
        paymentMethodIds=[],
        cashKycEnabled=False,
        cashKycPolicyVersion="cash-kyc-v1",
        cashKycMinConfidence=0.85,
        cashKycTtlDays=30,
        forceReverify=False,
    )


def _update(monkeypatch, user_id, inp, role="customer"):
    def _auth(jwt, info):
        info.context["user_id"] = user_id
        info.context["user_role"] = role

    monkeypatch.setattr(bm, "apply_optional_jwt", _auth)
    monkeypatch.setattr(bm.access_checker, "require_branch_access", AsyncMock())
    monkeypatch.setattr(bm.access_checker, "_user_can_hold_access", AsyncMock(return_value=True))
    monkeypatch.setattr(bm.branches_repo, "get_by_id", AsyncMock(return_value=_branch()))
    monkeypatch.setattr(
        bm.businesses_repo, "get_by_id", AsyncMock(return_value=SimpleNamespace(ownerId=ObjectId(OWNER)))
    )
    update = AsyncMock(return_value=None)
    monkeypatch.setattr(bm.branches_repo, "update", update)
    try:
        asyncio.run(
            bm.BranchMutation().update_branch(
                info=SimpleNamespace(context={}), branch_id="b1", input=inp
            )
        )
    except Exception as exc:  # update=None -> "Error al actualizar" si todo validó
        return update, str(exc)
    return update, ""


@pytest.mark.parametrize(
    "campo,valor",
    [
        ("cashKycEnabled", True),
        ("cashKycPolicyVersion", "cash-kyc-v2"),
        ("cashKycMinConfidence", 0.9),
        ("cashKycTtlDays", 10),
        ("forceReverify", True),
    ],
)
def test_manager_no_puede_cambiar_kyc(monkeypatch, campo, valor):
    update, err = _update(monkeypatch, MANAGER, UpdateBranchInput(**{campo: valor}))
    assert err == MENSAJE
    update.assert_not_awaited()


def test_dueno_puede_cambiar_kyc(monkeypatch):
    update, err = _update(monkeypatch, OWNER, UpdateBranchInput(cashKycEnabled=True))
    assert "Error al actualizar" in err
    assert update.await_args.args[1]["cashKycEnabled"] is True


def test_admin_puede_cambiar_kyc(monkeypatch):
    update, err = _update(monkeypatch, MANAGER, UpdateBranchInput(cashKycEnabled=True), role="admin")
    assert "Error al actualizar" in err
    assert update.await_args.args[1]["cashKycEnabled"] is True


def test_manager_reenviando_el_valor_actual_no_falla(monkeypatch):
    update, err = _update(
        monkeypatch, MANAGER, UpdateBranchInput(name="Nuevo", cashKycEnabled=False, cashKycTtlDays=30)
    )
    assert "Error al actualizar" in err
    assert update.await_args.args[1]["name"] == "Nuevo"


def test_manager_sigue_editando_el_resto_de_campos(monkeypatch):
    update, err = _update(monkeypatch, MANAGER, UpdateBranchInput(name="Otro"))
    assert "Error al actualizar" in err
    assert update.await_args.args[1] == {"name": "Otro"}
