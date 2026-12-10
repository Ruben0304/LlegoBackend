"""Límite de capas: la deuda de arquitectura puede bajar, nunca subir.

1. Las capas inferiores (services, repositories, clients, utils, domain) no importan de
   schema/ ni api/ (dependencia hacia arriba).
2. Los resolvers de schema/ y api/ no escriben en repositorios directamente: la lógica va en services/.

tests/layering_baseline.json guarda lo que hay hoy por archivo. Si arreglas uno, regenera con
`python tests/test_arquitectura_capas.py` y commitea el JSON (solo debe encoger)."""

import ast
import json
import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
BASELINE = Path(__file__).with_name("layering_baseline.json")
BAJAS = ("services", "repositories", "clients", "utils", "domain")
ALTAS = ("schema", "api")
ESCRITURA = re.compile(
    r"\b[a-z_]+_repo\.(?:create|update|delete|set|add|remove|mark|insert|upsert|toggle|increment|"
    r"approve|revoke|assign|clear|cancel|record|extend|save|push|link|unlink)[a-z_]*\("
)


def _py(carpeta):
    for p in sorted((RAIZ / carpeta).rglob("*.py")):
        if "__pycache__" not in p.parts:
            yield p


def _importes_hacia_arriba():
    out = {}
    for c in BAJAS:
        for p in _py(c):
            n = 0
            for nodo in ast.walk(ast.parse(p.read_text(encoding="utf-8-sig"))):
                mods = []
                if isinstance(nodo, ast.ImportFrom) and nodo.module and nodo.level == 0:
                    mods = [nodo.module]
                elif isinstance(nodo, ast.Import):
                    mods = [a.name for a in nodo.names]
                n += sum(1 for m in mods if m.split(".")[0] in ALTAS)
            if n:
                out[str(p.relative_to(RAIZ))] = n
    return out


def _escrituras_en_resolvers():
    out = {}
    for c in ALTAS:
        for p in _py(c):
            n = len(ESCRITURA.findall(p.read_text(encoding="utf-8-sig")))
            if n:
                out[str(p.relative_to(RAIZ))] = n
    return out


def _actual():
    return {"importes_hacia_arriba": _importes_hacia_arriba(), "escrituras_en_resolvers": _escrituras_en_resolvers()}


def _excesos(regla):
    base = json.loads(BASELINE.read_text(encoding="utf-8"))[regla]
    return {f: (n, base.get(f, 0)) for f, n in _actual()[regla].items() if n > base.get(f, 0)}


def test_las_capas_bajas_no_importan_de_schema_ni_api():
    assert not _excesos("importes_hacia_arriba"), _excesos("importes_hacia_arriba")


def test_los_resolvers_no_escriben_en_repositorios_nuevos():
    assert not _excesos("escrituras_en_resolvers"), _excesos("escrituras_en_resolvers")


if __name__ == "__main__":
    BASELINE.write_text(json.dumps(_actual(), indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    print("baseline escrito:", BASELINE)
