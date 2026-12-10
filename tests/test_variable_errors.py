"""Errores de validación de variables GraphQL: llegan con su mensaje y BAD_USER_INPUT,
no como INTERNAL_SERVER_ERROR (el KeyError del enum inválido los hacía parecer un fallo interno)."""
import asyncio
import enum

import pytest
import strawberry

from schema.extensions import UNEXPECTED_ERROR_MESSAGE, MaskUnexpectedErrors


@strawberry.enum
class Tipo(enum.Enum):
    RESTAURANT_ = "RESTAURANT_"


@strawberry.type
class _Query:
    @strawberry.field
    def ping(self) -> str:
        return "pong"


@strawberry.type
class _Mutation:
    @strawberry.mutation
    def registrar(self, tipos: list[Tipo], n: int) -> str:
        return "ok"

    @strawberry.mutation
    def roto(self) -> str:
        return {}.nada  # AttributeError


CAPTURED = []


class _Capture(strawberry.extensions.SchemaExtension):
    """Hace de ErrorLoggingExtension: ve original_error en on_request_end."""

    def on_operation(self):
        yield
        CAPTURED[:] = [e.original_error for e in (self.execution_context.result.errors or [])]


_schema = strawberry.Schema(query=_Query, mutation=_Mutation, extensions=[_Capture, MaskUnexpectedErrors])
_MUT = "mutation($tipos:[Tipo!]!,$n:Int!){ registrar(tipos:$tipos, n:$n) }"


def _run(query, variables=None):
    return asyncio.run(_schema.execute(query, variable_values=variables)).errors


@pytest.mark.parametrize(
    "variables,fragmento",
    [
        ({"tipos": ["RESTAURANT"], "n": 1}, "RESTAURANT"),  # enum inválido
        ({"n": 1}, "'$tipos'"),  # obligatoria ausente
        ({"tipos": [], "n": "x"}, "'$n'"),  # tipo equivocado
    ],
)
def test_variable_errors_keep_message_and_bad_user_input(variables, fragmento):
    errors = _run(_MUT, variables)
    assert len(errors) == 1
    formatted = errors[0].formatted
    assert fragmento in formatted["message"]
    assert formatted["message"] != UNEXPECTED_ERROR_MESSAGE
    assert formatted["extensions"]["code"] == "BAD_USER_INPUT"
    # No se registra como fallo del backend.
    assert CAPTURED == [None]


def test_unexpected_errors_still_masked_and_logged():
    errors = _run("mutation { roto }")
    assert errors[0].message == UNEXPECTED_ERROR_MESSAGE
    assert errors[0].formatted["extensions"]["code"] == "INTERNAL_SERVER_ERROR"
    assert isinstance(CAPTURED[0], AttributeError)
