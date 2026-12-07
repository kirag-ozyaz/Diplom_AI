# -*- coding: utf-8 -*-
"""Клиент V3 для Telegram-бота: тот же сценарий, что V3/scripts/v3_ask.py. (версия 2.1)"""
from __future__ import annotations

import os
import sys
from pathlib import Path

VARIANT = os.environ.get("V3_VARIANT", "bm25_e5+rerank")
TOP_K = int(os.environ.get("V3_TOP_K", "5"))

_retriever = None
_rag = None


def find_project_root(start: Path | None = None) -> Path:
    """Каталог репозитория, где есть ``V3/configs/v3_config.json``."""
    here = (start or Path(__file__).resolve()).resolve()
    for p in [here, *here.parents]:
        if (p / "V3" / "configs" / "v3_config.json").is_file():
            return p
    raise RuntimeError("Не найден корень проекта с V3/configs/v3_config.json")


def _env_url(name: str, default: str) -> str:
    """URL из переменной окружения ``name``; при отсутствии схемы добавляется ``http://``."""
    raw = (os.environ.get(name) or "").strip() or default
    return raw if "://" in raw else f"http://{raw}"


def _milvus_uri(default: str) -> str:
    """URI Milvus из ``MILVUS_URI`` или ``MILVUS_HOST``/``MILVUS_PORT``, иначе ``default``."""
    explicit = (os.environ.get("MILVUS_URI") or "").strip()
    if explicit:
        return explicit if "://" in explicit else f"http://{explicit}"
    host = (os.environ.get("MILVUS_HOST") or "").strip()
    port = (os.environ.get("MILVUS_PORT") or "").strip()
    if not host and not port:
        return default
    host = host or "localhost"
    port = port or "19530"
    if "://" in host:
        return host if host.rsplit(":", 1)[-1].isdigit() else f"{host}:{port}"
    return f"http://{host}:{port}"


def warmup() -> None:
    """Один экземпляр HybridRetrieverV3 + V3RAGPipeline на процесс."""
    global _retriever, _rag
    if _retriever is not None and _rag is not None:
        return
    root = find_project_root()
    v3_src = str(root / "V3" / "src")
    if v3_src not in sys.path:
        sys.path.insert(0, v3_src)
    from retrieval_v3.hybrid_retriever import HybridRetrieverV3
    from retrieval_v3.rag_pipeline import V3RAGPipeline

    config_path = root / "V3" / "configs" / "v3_config.json"
    _retriever = HybridRetrieverV3(config_path)
    _retriever.v2cfg["milvus_uri"] = _milvus_uri(
        _retriever.v2cfg.get("milvus_uri", "http://localhost:19530")
    )
    _rag = V3RAGPipeline(
        ollama_url=_env_url("OLLAMA_HOST", "http://localhost:11434"),
        model_name=os.environ.get("OLLAMA_MODEL", "qwen2.5:14b-instruct-q4_K_M"),
    )


def preload_ollama() -> float:
    """Отправляет короткий запрос в Ollama при старте, чтобы модель загрузилась заранее."""
    import time
    import requests

    warmup()
    from retrieval_v3.rag_pipeline import NUM_CTX

    t0 = time.perf_counter()
    payload = {
        "model": _rag.model_name,
        "prompt": "Ответь одним словом: готов.",
        "stream": False,
        "keep_alive": "30m",
        "options": {"num_predict": 4, "num_ctx": NUM_CTX},
    }
    resp = requests.post(
        f"{_rag.ollama_url}/api/generate",
        json=payload,
        headers={"Connection": "close"},
        timeout=(10, 180),
    )
    resp.raise_for_status()
    return round(time.perf_counter() - t0, 2)


def ask_pue(question: str, variant: str = VARIANT, top_k: int = TOP_K) -> dict:
    """Поиск V3 и ответ со ссылками на пункты ПУЭ (вариант по умолчанию bm25_e5+rerank)."""
    warmup()
    return _rag.ask(question, _retriever, variant=variant, top_k=top_k)
