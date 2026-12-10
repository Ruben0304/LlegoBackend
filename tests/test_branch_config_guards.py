"""#60 moneda USD por defecto y #61 transferencia exige cuentas bancarias."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId
from graphql import GraphQLError

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import repositories
import schema.branches.mutations as bm
import schema.businesses.mutations as busm
import schema.payments.queries as pq
from domain.models import BranchSchedule
from schema.branches.inputs import TransferAccountInput, UpdateBranchInput
from schema.branches.mutations import require_transfer_accounts
from schema.branches.types import AcceptedCurrency

USER = str(ObjectId())
BUSINESS = str(ObjectId())
TRANSFER = SimpleNamespace(method="transfer")
CASH = SimpleNamespace(method="cash")
CUENTA = TransferAccountInput(cardNumber="9234567890123456", confirmPhone="53123456")


def _pm(monkeypatch, *methods):
    monkeypatch.setattr(
        repositories.payment_methods_repo, "get_by_ids", AsyncMock(return_value=list(methods))
    )


def _auth(jwt, info):
    info.context["user_id"] = USER


# --- helper -----------------------------------------------------------------


def test_helper_transferencia_sin_cuentas_falla():
    with pytest.raises(Exception, match="al menos una cuenta"):
        require_transfer_accounts([TRANSFER, CASH], [])


def test_helper_transferencia_con_cuentas_o_sin_transferencia_pasa():
    require_transfer_accounts([TRANSFER], [{"cardNumber": "1"}])
    require_transfer_accounts([CASH], [])


# --- createBranch -----------------------------------------------------------


def _create_input(**over):
    base = dict(
        businessId=BUSINESS, name="Sucursal", address=None, phone="123",
        coordinates=SimpleNamespace(lat=23.1, lng=-82.3),
        schedule=None, managerIds=None, avatar=None, coverImage=None, socialMedia=None,
        tipos=[SimpleNamespace(value="tienda")], paymentMethodIds=["pm1"],
        useAppMessaging=True, catalogOnly=False, pickupEnabled=False, vehicles=None,
        acceptedCurrency=None, exchangeRate=None, accounts=None,
        cashKycEnabled=False, cashKycPolicyVersion="v", cashKycMinConfidence=0.85, cashKycTtlDays=30,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _patch_create(monkeypatch, *methods):
    monkeypatch.setattr(bm, "apply_optional_jwt", _auth)
    monkeypatch.setattr(bm.access_checker, "require_business_access", AsyncMock())
    monkeypatch.setattr(bm, "generate_branch_code", AsyncMock(return_value="suc"))
    monkeypatch.setattr(bm, "expand_schedule_input", lambda s: BranchSchedule(days=[]))
    _pm(monkeypatch, *methods)
    create = AsyncMock(side_effect=RuntimeError("stop"))
    monkeypatch.setattr(bm.branches_repo, "create", create)
    return create


def _create(inp):
    return asyncio.run(
        bm.BranchMutation().create_branch(info=SimpleNamespace(context={}), input=inp)
    )


def test_create_branch_sin_moneda_queda_en_usd(monkeypatch):
    create = _patch_create(monkeypatch, CASH)
    with pytest.raises(RuntimeError):
        _create(_create_input())
    assert create.await_args.args[0].acceptedCurrency == "USD"


def test_create_branch_respeta_la_moneda_enviada(monkeypatch):
    create = _patch_create(monkeypatch, CASH)
    with pytest.raises(RuntimeError):
        _create(_create_input(acceptedCurrency=SimpleNamespace(value="CUP")))
    assert create.await_args.args[0].acceptedCurrency == "CUP"


def test_create_branch_exchange_rate_sin_both_sigue_prohibido(monkeypatch):
    create = _patch_create(monkeypatch, CASH)
    with pytest.raises(Exception, match="solo aplica cuando acceptedCurrency es BOTH"):
        _create(_create_input(exchangeRate=500))
    create.assert_not_awaited()


def test_create_branch_both_exige_exchange_rate(monkeypatch):
    create = _patch_create(monkeypatch, CASH)
    with pytest.raises(GraphQLError, match="exchangeRate es obligatorio") as exc:
        _create(_create_input(acceptedCurrency=SimpleNamespace(value="BOTH")))
    assert exc.value.extensions["code"] == "VALIDATION_ERROR"
    create.assert_not_awaited()


def test_create_branch_both_con_exchange_rate_crea(monkeypatch):
    create = _patch_create(monkeypatch, CASH)
    with pytest.raises(RuntimeError):
        _create(_create_input(acceptedCurrency=SimpleNamespace(value="BOTH"), exchangeRate=500))
    assert create.await_args.args[0].exchangeRate == 500


def test_create_branch_transferencia_sin_cuentas_falla_antes_de_crear(monkeypatch):
    create = _patch_create(monkeypatch, TRANSFER)
    with pytest.raises(Exception, match="al menos una cuenta"):
        _create(_create_input())
    create.assert_not_awaited()


def test_create_branch_transferencia_con_cuentas_crea(monkeypatch):
    create = _patch_create(monkeypatch, TRANSFER)
    with pytest.raises(RuntimeError):
        _create(_create_input(accounts=[CUENTA]))
    assert create.await_args.args[0].accounts


# --- updateBranch -----------------------------------------------------------


def _update(monkeypatch, branch, inp):
    monkeypatch.setattr(bm, "apply_optional_jwt", _auth)
    monkeypatch.setattr(bm.access_checker, "require_branch_access", AsyncMock())
    monkeypatch.setattr(bm.branches_repo, "get_by_id", AsyncMock(return_value=branch))
    update = AsyncMock(return_value=None)
    monkeypatch.setattr(bm.branches_repo, "update", update)
    try:
        asyncio.run(
            bm.BranchMutation().update_branch(
                info=SimpleNamespace(context={}), branch_id="b1", input=inp
            )
        )
    except Exception as exc:  # update=None -> "Error al actualizar" cuando todo valida
        return update, str(exc)
    return update, ""


def _branch(accounts=(), method_ids=("pm1",), exchange_rate=None):
    return SimpleNamespace(
        accounts=list(accounts), paymentMethodIds=list(method_ids), acceptedCurrency="USD",
        exchangeRate=exchange_rate,
    )


def test_update_no_deja_sin_cuentas_una_sucursal_con_transferencia(monkeypatch):
    _pm(monkeypatch, TRANSFER)
    update, err = _update(monkeypatch, _branch(accounts=[CUENTA]), UpdateBranchInput(accounts=[]))
    assert "al menos una cuenta" in err
    update.assert_not_awaited()


def test_update_a_both_sin_exchange_rate_falla(monkeypatch):
    _pm(monkeypatch, CASH)
    update, err = _update(
        monkeypatch, _branch(), UpdateBranchInput(acceptedCurrency=AcceptedCurrency.BOTH)
    )
    assert "exchangeRate es obligatorio" in err
    update.assert_not_awaited()


def test_update_a_both_con_exchange_rate_nuevo_o_previo_pasa(monkeypatch):
    _pm(monkeypatch, CASH)
    _, err = _update(
        monkeypatch,
        _branch(),
        UpdateBranchInput(acceptedCurrency=AcceptedCurrency.BOTH, exchangeRate=500),
    )
    assert "exchangeRate" not in err
    _, err = _update(
        monkeypatch,
        _branch(exchange_rate=500),
        UpdateBranchInput(acceptedCurrency=AcceptedCurrency.BOTH),
    )
    assert "exchangeRate" not in err


def test_update_no_habilita_transferencia_sin_cuentas(monkeypatch):
    _pm(monkeypatch, TRANSFER, CASH)
    update, err = _update(
        monkeypatch, _branch(), UpdateBranchInput(paymentMethodIds=["pm1", "pm2"])
    )
    assert "al menos una cuenta" in err
    update.assert_not_awaited()


def test_update_habilita_transferencia_si_envia_cuentas_a_la_vez(monkeypatch):
    _pm(monkeypatch, TRANSFER)
    update, err = _update(
        monkeypatch, _branch(), UpdateBranchInput(paymentMethodIds=["pm1"], accounts=[CUENTA])
    )
    assert "Error al actualizar" in err
    assert update.await_args.args[1]["accounts"][0]["cardNumber"] == "9234567890123456"


def test_update_vaciar_cuentas_sin_transferencia_vale(monkeypatch):
    _pm(monkeypatch, CASH)
    update, err = _update(monkeypatch, _branch(accounts=[CUENTA]), UpdateBranchInput(accounts=[]))
    assert "Error al actualizar" in err
    assert update.await_args.args[1]["accounts"] == []


def test_update_quitar_transferencia_a_la_vez_que_las_cuentas_vale(monkeypatch):
    _pm(monkeypatch, CASH)
    update, err = _update(
        monkeypatch,
        _branch(accounts=[CUENTA]),
        UpdateBranchInput(paymentMethodIds=["pm2"], accounts=[]),
    )
    assert "Error al actualizar" in err


# --- registerBusiness / registerMultipleBusinesses ---------------------------


def test_moneda_sucursal_usd_por_defecto():
    assert busm._moneda_sucursal(SimpleNamespace(acceptedCurrency=None)) == "USD"
    assert (
        busm._moneda_sucursal(SimpleNamespace(acceptedCurrency=SimpleNamespace(value="BOTH")))
        == "BOTH"
    )


def _register_branch(**over):
    base = dict(
        name="S", address=None, phone="1", coordinates=SimpleNamespace(lat=1.0, lng=2.0),
        schedule=None, avatar=None, coverImage=None, socialMedia=None, pickupEnabled=False,
        tipos=[SimpleNamespace(value="tienda")], paymentMethodIds=["pm1"], catalogOnly=False,
        acceptedCurrency=None, exchangeRate=None, accounts=None,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _patch_register(monkeypatch, *methods):
    monkeypatch.setattr(busm, "apply_optional_jwt", _auth)
    monkeypatch.setattr(busm, "_initial_approval", AsyncMock(return_value={"isActive": True, "approvalStatus": "approved"}))
    monkeypatch.setattr(busm, "expand_schedule_input", lambda s: BranchSchedule(days=[]))
    monkeypatch.setattr(busm.businesses_repo, "create", AsyncMock(side_effect=lambda b: b))
    monkeypatch.setattr(busm.users_repo, "add_business_id", AsyncMock())
    monkeypatch.setattr(busm.users_repo, "remove_business_id", AsyncMock())
    monkeypatch.setattr(busm.businesses_repo, "delete", AsyncMock())
    monkeypatch.setattr(busm.branches_repo, "delete", AsyncMock())
    _pm(monkeypatch, *methods)
    create = AsyncMock(side_effect=RuntimeError("stop"))
    monkeypatch.setattr(busm.branches_repo, "create", create)
    return create


def _register(branch):
    return asyncio.run(
        busm.BusinessMutation().register_business(
            info=SimpleNamespace(context={}),
            business_input=SimpleNamespace(name="N", avatar=None, description=None, tags=None),
            branches_input=[branch],
        )
    )


def test_register_business_sin_moneda_queda_en_usd(monkeypatch):
    create = _patch_register(monkeypatch, CASH)
    with pytest.raises(RuntimeError):
        _register(_register_branch())
    assert create.await_args.args[0].acceptedCurrency == "USD"


def test_register_business_both_exige_exchange_rate(monkeypatch):
    create = _patch_register(monkeypatch, CASH)
    with pytest.raises(GraphQLError, match="exchangeRate es obligatorio") as exc:
        _register(_register_branch(acceptedCurrency=SimpleNamespace(value="BOTH")))
    assert exc.value.extensions["code"] == "VALIDATION_ERROR"
    create.assert_not_awaited()


def test_register_business_transferencia_sin_cuentas_falla(monkeypatch):
    create = _patch_register(monkeypatch, TRANSFER)
    with pytest.raises(Exception, match="al menos una cuenta"):
        _register(_register_branch())
    create.assert_not_awaited()


def test_register_multiple_transferencia_sin_cuentas_falla(monkeypatch):
    create = _patch_register(monkeypatch, TRANSFER)
    data = SimpleNamespace(
        business=SimpleNamespace(name="N", avatar=None, description=None, tags=None),
        branches=[_register_branch()],
    )
    with pytest.raises(Exception, match="al menos una cuenta"):
        asyncio.run(
            busm.BusinessMutation().register_multiple_businesses(
                info=SimpleNamespace(context={}), businesses_input=[data]
            )
        )
    create.assert_not_awaited()


def test_register_multiple_sin_moneda_queda_en_usd(monkeypatch):
    create = _patch_register(monkeypatch, CASH)
    data = SimpleNamespace(
        business=SimpleNamespace(name="N", avatar=None, description=None, tags=None),
        branches=[_register_branch()],
    )
    with pytest.raises(Exception, match="stop"):
        asyncio.run(
            busm.BusinessMutation().register_multiple_businesses(
                info=SimpleNamespace(context={}), businesses_input=[data]
            )
        )
    assert create.await_args.args[0].acceptedCurrency == "USD"


# --- paymentMethods(branchId) ------------------------------------------------


def _list_methods(monkeypatch, accounts):
    branch = SimpleNamespace(paymentMethodIds=["a", "b"], accounts=accounts)
    monkeypatch.setattr(pq.branches_repo, "get_by_id", AsyncMock(return_value=branch))
    monkeypatch.setattr(
        pq.payment_methods_repo, "get_by_ids", AsyncMock(return_value=[CASH, TRANSFER])
    )
    monkeypatch.setattr(pq, "_payment_method_to_type", lambda pm: pm)
    return asyncio.run(
        pq.PaymentMethodQuery().payment_methods(info=SimpleNamespace(context={}), branch_id="b1")
    )


def test_payment_methods_oculta_transferencia_sin_cuentas(monkeypatch):
    assert [pm.method for pm in _list_methods(monkeypatch, [])] == ["cash"]


def test_payment_methods_ofrece_transferencia_con_cuentas(monkeypatch):
    assert [pm.method for pm in _list_methods(monkeypatch, [CUENTA])] == ["cash", "transfer"]
