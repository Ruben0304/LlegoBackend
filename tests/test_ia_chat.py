"""Chat libre, herramientas y streaming de `services/ia_service` + los servicios que lo usan.

Todo simulado: sin red, sin Mongo, sin Qdrant, sin IA real.
"""
import asyncio
from types import SimpleNamespace

import pytest

from services import ia_service
from services.ia_service import ToolCall


def run(coro):
    return asyncio.run(coro)


# ---------- helpers puros ----------

def test_to_openai_tools_converts_input_schema():
    tools = [{"name": "search_products", "description": "Busca", "input_schema": {"type": "object", "properties": {"queries": {"type": "array"}}}}]
    out = ia_service.to_openai_tools(tools)
    assert out == [{"type": "function", "function": {"name": "search_products", "description": "Busca", "parameters": tools[0]["input_schema"]}}]


def test_strip_reasoning_removes_think_blocks():
    assert ia_service.strip_reasoning("<think>pienso\nmucho</think>Hola") == "Hola"
    assert ia_service.strip_reasoning("  Hola  ") == "Hola"
    assert ia_service.strip_reasoning("") == ""


def test_tool_result_message_shape():
    assert ia_service.tool_result_message("c1", "ok") == {"role": "tool", "tool_call_id": "c1", "content": "ok"}


# ---------- cliente simulado ----------

class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


def _client(monkeypatch, responses):
    comps = FakeCompletions(responses)
    monkeypatch.setattr(ia_service, "get_ia_client", lambda: SimpleNamespace(chat=SimpleNamespace(completions=comps)))
    return comps


def _tc(id_, name, args):
    return SimpleNamespace(id=id_, function=SimpleNamespace(name=name, arguments=args))


def _resp(content=None, tool_calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))])


TOOLS = [{"name": "search_products", "description": "x", "input_schema": {"type": "object", "properties": {}}}]


def test_chat_text_adds_system_and_strips_reasoning(monkeypatch):
    comps = _client(monkeypatch, [_resp("<think>x</think>Respuesta")])
    out = run(ia_service.chat_text([{"role": "user", "content": "hola"}], system="Sé breve", max_tokens=50))
    assert out == "Respuesta"
    sent = comps.calls[0]
    assert sent["messages"][0] == {"role": "system", "content": "Sé breve"}
    assert sent["messages"][1]["content"] == "hola" and sent["max_tokens"] == 50


def test_chat_turn_parses_tool_calls_and_builds_assistant_message(monkeypatch):
    comps = _client(monkeypatch, [_resp(None, [_tc("c1", "search_products", '{"queries": ["pizza", "pasta"]}')])])
    turn = run(ia_service.chat_turn([{"role": "user", "content": "quiero pizza"}], TOOLS, system="S"))
    assert turn.text == ""
    assert turn.tool_calls == [ToolCall(id="c1", name="search_products", input={"queries": ["pizza", "pasta"]})]
    assert turn.message["role"] == "assistant" and turn.message["content"] is None
    assert turn.message["tool_calls"] == [
        {"id": "c1", "type": "function", "function": {"name": "search_products", "arguments": '{"queries": ["pizza", "pasta"]}'}}
    ]
    sent = comps.calls[0]
    assert sent["tool_choice"] == "auto" and sent["tools"][0]["function"]["name"] == "search_products"


def test_chat_turn_direct_answer_has_no_tool_calls(monkeypatch):
    _client(monkeypatch, [_resp("¡Hola!")])
    turn = run(ia_service.chat_turn([{"role": "user", "content": "hola"}], TOOLS))
    assert turn.text == "¡Hola!" and turn.tool_calls == [] and "tool_calls" not in turn.message


def test_chat_turn_tolerates_broken_arguments(monkeypatch):
    _client(monkeypatch, [_resp(None, [_tc("c1", "search_products", "{no es json")])])
    turn = run(ia_service.chat_turn([{"role": "user", "content": "x"}], TOOLS))
    assert turn.tool_calls[0].input == {}


def test_chat_turn_recovers_json_wrapped_in_text(monkeypatch):
    _client(monkeypatch, [_resp(None, [_tc("c1", "search_products", 'Aquí: {"queries": ["a"]} listo')])])
    turn = run(ia_service.chat_turn([{"role": "user", "content": "x"}], TOOLS))
    assert turn.tool_calls[0].input == {"queries": ["a"]}


def _chunk(content=None):
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=content))])


class FakeStream:
    def __init__(self, chunks):
        self.chunks = chunks

    def __aiter__(self):
        async def gen():
            for c in self.chunks:
                yield c
        return gen()


def test_stream_text_yields_content_only(monkeypatch):
    chunks = [SimpleNamespace(choices=[]), _chunk(None), _chunk("Hola "), _chunk("mundo"), _chunk("")]
    comps = _client(monkeypatch, [FakeStream(chunks)])

    async def collect():
        return [p async for p in ia_service.stream_text([{"role": "user", "content": "x"}], system="S", tools=TOOLS, tool_choice="none")]

    assert run(collect()) == ["Hola ", "mundo"]
    sent = comps.calls[0]
    assert sent["stream"] is True and sent["tool_choice"] == "none" and sent["tools"]


def test_stream_text_hides_think_blocks(monkeypatch):
    _client(monkeypatch, [FakeStream([_chunk("<think>"), _chunk("razono"), _chunk("</think>Listo"), _chunk("!")])])

    async def collect():
        return [p async for p in ia_service.stream_text([{"role": "user", "content": "x"}])]

    assert "".join(run(collect())) == "Listo!"


# ---------- chat RAG con herramientas ----------

PIZZA = "69a71b38b1f4a6030323816d"


class FakeMemory:
    def __init__(self):
        self.saved = []

    async def add_message(self, session_id, role, content):
        self.saved.append((role, content))

    async def get_conversation_history(self, session_id, limit=10):
        return []  # el servicio añade él mismo el mensaje actual del usuario


def _rag(monkeypatch):
    from services import ai_rag_service
    from services.ai_rag_service import AiRagService

    memory = FakeMemory()
    monkeypatch.setattr(ai_rag_service, "chat_memory_repo", memory)

    class Under(AiRagService):
        def __init__(self):
            self.agent_system_prompt = "SYS"
            self.agent_tools = TOOLS

        async def _run_agent_tool(self, block):
            return {
                "id": block.id,
                "data": {
                    "result_text": "Candidatos: Pizza Margarita",
                    "products": [{"id": PIZZA, "name": "Pizza Margarita"}],
                    "branches": [],
                },
            }

    return Under(), memory


async def _collect(rag):
    return [e async for e in rag.stream_message("quiero pizza", "u1")]


def test_stream_message_runs_tool_then_streams_answer(monkeypatch):
    rag, memory = _rag(monkeypatch)
    seen = {}

    async def fake_turn(messages, tools, **kw):
        seen["turn1_choice"] = kw["tool_choice"]
        call = ToolCall(id="c1", name="search_products", input={"queries": ["pizza"]})
        return ia_service.ChatTurn(
            text="",
            tool_calls=[call],
            message={"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "search_products", "arguments": "{}"}}]},
        )

    async def fake_stream(messages, **kw):
        seen["turn2_messages"] = messages
        seen["turn2_choice"] = kw["tool_choice"]
        for piece in ["Te recomiendo la ", "Pizza Margarita", "."]:
            yield piece

    monkeypatch.setattr(ia_service, "chat_turn", fake_turn)
    monkeypatch.setattr(ia_service, "stream_text", fake_stream)

    events = run(_collect(rag))

    assert [e["type"] for e in events] == ["delta", "delta", "delta", "final"]
    final = events[-1]
    assert final["accumulated_text"] == "Te recomiendo la Pizza Margarita."
    assert final["response_type"] == "search_products" and final["suggested_product_ids"] == [PIZZA]
    # historial del turno 2: usuario, asistente con tool_calls, resultado de la herramienta
    roles = [m["role"] for m in seen["turn2_messages"]]
    assert roles == ["user", "assistant", "tool"]
    assert seen["turn2_messages"][-1] == {"role": "tool", "tool_call_id": "c1", "content": "Candidatos: Pizza Margarita"}
    assert seen["turn1_choice"] == "auto" and seen["turn2_choice"] == "none"
    assert memory.saved[-1] == ("assistant", "Te recomiendo la Pizza Margarita.")


def test_stream_message_direct_answer_skips_search(monkeypatch):
    rag, _ = _rag(monkeypatch)

    async def fake_turn(messages, tools, **kw):
        return ia_service.ChatTurn(text="¡Hola! Soy el asistente de Llego.", tool_calls=[], message={"role": "assistant", "content": "x"})

    monkeypatch.setattr(ia_service, "chat_turn", fake_turn)
    events = run(_collect(rag))
    assert [e["type"] for e in events] == ["delta", "final"]
    assert events[-1]["response_type"] == "general_response" and events[-1]["suggested_product_ids"] == []


def test_stream_message_falls_back_when_the_model_fails(monkeypatch):
    rag, _ = _rag(monkeypatch)

    async def boom(*a, **k):
        raise RuntimeError("oMLX caído")

    async def fallback(messages, **kw):
        return "Respuesta de respaldo"

    monkeypatch.setattr(ia_service, "chat_turn", boom)
    monkeypatch.setattr(ia_service, "chat_text", fallback)
    events = run(_collect(rag))
    assert events[-1]["accumulated_text"] == "Respuesta de respaldo" and events[-1]["response_type"] == "general_response"


def test_generate_json_output_goes_through_ia_service(monkeypatch):
    from pydantic import BaseModel

    class Out(BaseModel):
        x: int

    seen = {}

    async def fake_generate_json(model_cls, parts, **kw):
        seen.update(parts=parts, **kw)
        return model_cls(x=1)

    monkeypatch.setattr(ia_service, "generate_json", fake_generate_json)
    rag, _ = _rag(monkeypatch)
    out = run(rag._generate_json_output("sistema", "usuario", Out, 300))
    assert out == Out(x=1)
    assert seen["parts"] == ["usuario"] and seen["system"] == "sistema" and seen["max_tokens"] == 300 and seen["temperature"] == 0.0


# ---------- análisis de errores ----------

def test_error_analysis_uses_ia_and_is_disabled_without_model(monkeypatch):
    from domain.error_logs import GeminiAnalysis
    from services.error_analysis_service import ErrorAnalysisService

    analysis = GeminiAnalysis(
        resumen="r", tipo_error="t", causa_probable="c", soluciones=["s"], severidad="media", requiere_accion_inmediata=False
    )
    seen = {}

    async def fake_generate_json(model_cls, parts, **kw):
        seen.update(model_cls=model_cls, parts=parts, **kw)
        return analysis

    monkeypatch.setattr(ia_service, "generate_json", fake_generate_json)
    svc = ErrorAnalysisService()
    svc.model_name = "algún-modelo"
    out = run(svc.analyze_error("ValueError", "boom", "trace", "/x", "GET", "backend"))
    assert out == analysis and seen["model_cls"] is GeminiAnalysis and "ValueError" in seen["parts"][0]

    svc.model_name = None
    assert run(svc.analyze_error("ValueError", "boom")) is None


def test_error_analysis_returns_none_when_ia_fails(monkeypatch):
    from services.error_analysis_service import ErrorAnalysisService

    async def boom(*a, **k):
        raise ia_service.IAResponseError("validation failed")

    monkeypatch.setattr(ia_service, "generate_json", boom)
    svc = ErrorAnalysisService()
    svc.model_name = "m"
    assert run(svc.analyze_error("E", "m")) is None


# ---------- índice de complementos ----------

def test_complements_ask_one_returns_answer_or_none(monkeypatch):
    from services.product_complements_indexing_service import (
        ProductComplementsIndexingService,
        _ComplementsAnswer,
    )

    calls = []

    async def fake_generate_json(model_cls, parts, **kw):
        calls.append(parts)
        if "falla" in parts[0]:
            raise ia_service.IAResponseError("validation failed")
        return _ComplementsAnswer.model_validate({"own": [{"n": 2, "why": "bebida"}], "host_of": [{"n": 1, "strength": 0.8, "why": "pega"}]})

    monkeypatch.setattr(ia_service, "generate_json", fake_generate_json)
    svc = ProductComplementsIndexingService()

    async def scenario():
        sem = asyncio.Semaphore(2)  # dentro del bucle: en Python < 3.10 se liga al bucle al crearse
        ok = await svc._ask_one(sem, {"custom_id": "p1", "prompt": "ok"})
        bad = await svc._ask_one(sem, {"custom_id": "p2", "prompt": "falla"})
        return ok, bad

    (pid, answer), (pid2, answer2) = run(scenario())
    assert pid == "p1" and answer.own[0].n == 2 and answer.host_of[0].strength == 0.8
    assert pid2 == "p2" and answer2 is None


def test_complements_answer_accepts_numbers_as_strings():
    from services.product_complements_indexing_service import _ComplementsAnswer

    a = _ComplementsAnswer.model_validate_json('{"own":[{"n":"3","why":"x"}],"host_of":[]}')
    assert a.own[0].n == 3
