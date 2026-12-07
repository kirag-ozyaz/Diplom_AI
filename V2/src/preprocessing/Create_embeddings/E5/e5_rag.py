"""Обёртка V2: поиск E5 через RetrievalClient (режим e5), без генерации ответа."""
from pathlib import Path
import sys

def bootstrap():
    """Находит корень V2/проекта и настраивает sys.path."""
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
        super().__init__('e5',project_root,config)

def create_retriever(project_root=None,config=None):
    """Клиент поиска E5 для скриптов load_data_e5 / query_e5."""
    return RAG(project_root,config)
