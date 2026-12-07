"""Обёртка V2: текстовый поиск (режим base) через retrieval_eval.RetrievalClient без генерации ответа."""
from pathlib import Path
import sys

def bootstrap():
    """Находит корень V2 и добавляет src в sys.path."""
    for root in Path(__file__).resolve().parents:
        if (root/'configs/pipeline.json').is_file() and (root/'src/retrieval_eval').is_dir():
            sys.path.insert(0,str(root/'src'))
            return root
    raise RuntimeError('Не найдена папка V2')

bootstrap()
from retrieval_eval.api import RetrievalClient

class RAG(RetrievalClient):
    """Совместимость только с новым RetrievalClient; генерации ответа нет."""
    def __init__(self,project_root=None,config=None):
        super().__init__('base',project_root,config)

def create_retriever(project_root=None,config=None):
    """Фабрика RAG для legacy-скриптов (load/search Milvus)."""
    return RAG(project_root,config)
