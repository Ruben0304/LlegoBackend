"""Servicio de embeddings (API compatible con OpenAI: Qwen3-Embedding en oMLX)."""
from typing import List, Optional

from clients import get_ia_sync_client
from core.config import settings

# Máximo de textos por petición, para no saturar el oMLX compartido con SunCar.
_BATCH = 64


class EmbeddingsDisabledError(RuntimeError):
    """IA_EMBEDDING_MODEL está vacío: la búsqueda semántica está apagada a propósito."""


class EmbeddingService:
    """Genera vectores de `settings.embedding_dimension` dimensiones, ya normalizados.

    Con `IA_EMBEDDING_MODEL` vacío falla al instante, sin llamar a la IA. Los llamadores
    ya lo toleran: la búsqueda cae a texto y el indexado al crear productos se omite.
    """

    def __init__(self):
        if not settings.ia_embedding_model:
            raise EmbeddingsDisabledError("Embeddings desactivados (IA_EMBEDDING_MODEL vacío)")
        self.client = get_ia_sync_client()
        self.model = settings.ia_embedding_model
        self.dimension = settings.embedding_dimension

    @staticmethod
    def _prepare(text: str, task_type: Optional[str]) -> str:
        """Las consultas llevan instrucción delante; los documentos van tal cual."""
        if task_type == settings.query_task_type:
            return f"Instruct: {settings.embedding_query_instruction}\nQuery: {text}"
        return text

    def _embed(self, texts: List[str]) -> List[List[float]]:
        result = self.client.embeddings.create(
            model=self.model,
            input=texts,
            dimensions=self.dimension,
        )
        # `index` garantiza el orden aunque el servidor devuelva los datos desordenados.
        return [item.embedding for item in sorted(result.data, key=lambda d: d.index)]

    def generate_embedding(self, text: str, task_type: Optional[str] = None) -> List[float]:
        """Embedding de un texto. task_type: RETRIEVAL_DOCUMENT (por defecto) o RETRIEVAL_QUERY."""
        task_type = task_type or settings.embedding_task_type
        return self._embed([self._prepare(text, task_type)])[0]

    def generate_embeddings_batch(
        self, texts: List[str], task_type: Optional[str] = None
    ) -> List[List[float]]:
        """Embeddings de varios textos, en el mismo orden."""
        if not texts:
            return []
        task_type = task_type or settings.embedding_task_type
        prepared = [self._prepare(t, task_type) for t in texts]
        out: List[List[float]] = []
        for i in range(0, len(prepared), _BATCH):
            out.extend(self._embed(prepared[i : i + _BATCH]))
        return out
