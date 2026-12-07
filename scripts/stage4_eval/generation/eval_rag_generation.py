# -*- coding: utf-8 -*-
"""
Этап 4+: оценка generation / citation / groundedness на том же наборе
вопросов, что и Hit@k (data/rag_eval_questions/eval_questions.json).

Режимы:
  live   — Milvus + Ollama через src.rag.rag_service.answer
  mock   — офлайн: контекст из data/chunked/*.jsonl (и опционально hit@k JSON)
  dry-run — то же, что mock (алиас)

Запуск из корневого каталога проекта:
  python scripts/stage4_eval/generation/eval_rag_generation.py
  python scripts/stage4_eval/generation/eval_rag_generation.py --mode live
  python scripts/stage4_eval/generation/eval_rag_generation.py --mode mock --limit 5

Инфра:
  python scripts/infra_start_system/start_milvus.py
  python scripts/infra_start_system/start_milvus_logs.py   # снимок логов после сбоя Milvus
  python scripts/infra_start_system/start_ollama.py --pull
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from _bootstrap import setup_paths  # noqa: E402

ROOT = setup_paths()
CHUNKED_DIR = ROOT / "data" / "chunked"

from report_paths import (  # noqa: E402
    STAGE4_GEN_RESULTS,
    STAGE4_HITK_RESULTS,
    STAGE4_QUESTIONS,
)

QUESTIONS_PATH = STAGE4_QUESTIONS
HITK_JSON = STAGE4_HITK_RESULTS
DEFAULT_OUT = STAGE4_GEN_RESULTS
sys.path.insert(0, str(ROOT / "src" / "preprocessing" / "Create_embeddings"))


def load_hitk_map(hitk_path: Path) -> dict[Any, dict[str, bool]]:
    """id вопроса → hit@1 / @3 / @5 из stage4_hitk_results.json."""
    if not hitk_path.is_file():
        return {}
    hitk = json.loads(hitk_path.read_text(encoding="utf-8"))
    out: dict[Any, dict[str, bool]] = {}
    for row in hitk.get("details") or []:
        hits = row.get("hit") or {}
        out[row.get("id")] = {
            "@1": bool(hits.get("@1")),
            "@3": bool(hits.get("@3")),
            "@5": bool(hits.get("@5")),
        }
    return out


def hitk_triple(
    hitk_map: dict[Any, dict[str, bool]], qid: Any
) -> tuple[bool | None, bool | None, bool | None]:
    """Hitk triple."""
    if not hitk_map:
        return None, None, None
    row = hitk_map.get(qid)
    if not row:
        return None, None, None
    return row.get("@1"), row.get("@3"), row.get("@5")


def log_generation_progress_header(*, hitk_aligned: bool) -> None:
    """Баннер и легенда полей перед строками [id] cite=… (после init RAG на 1-м вопросе)."""
    from stage4_console import log_line, stage_banner  # noqa: E402

    stage_banner("Прогресс по вопросам (generation)", step="")
    if hitk_aligned:
        log_line(
            "[*] hit1, hit3, hit5 — показатель: попал ли эталонный пункт (expected_clause) "
            "в top-1, top-3 или top-5 чанков при отдельном прогоне Hit@k "
            "(stage4_hitk_results.json); None — нет записи по id"
        )
    else:
        log_line(
            "[*] hit1, hit3, hit5 — н/д (нет stage4_hitk_results.json или указан --no-hitk)"
        )
    log_line(
        "[*] cite — цитирование эталонного пункта (в ответе или в контексте); "
        "    t — время обработки вопроса (с), ответ RAG + метрики (+ LLM-judge, если включён)"
    )
    log_line(
        "[*] g — обоснованность (groundedness) (0–1): насколько формулировки ответа опираются на "
        "        выданные чанки — доля предложений, у которых ≥30% значимых слов есть в контексте "
        "        (не «с потолка»; честный отказ при пустом контексте может дать 1.0)"
    )
    log_line(
        "[*] r — релевантность (relevance) (0–1): попал ли эталонный пункт ПУЭ (expected_clause) "
        "        в смысл ответа — 1.0 если номер пункта в ответе; 0.7 если пункт в контексте и ответ "
        "        по делу; 0.3 если только Hit@5; 0.5 честный отказ при промахе retrieval"
    )


def clause_in_text(clause: str, text: str) -> bool:
    """Те же эвристики, что в eval_retrieval_hitk.py."""
    if not clause or not text:
        return False
    escaped = re.escape(clause)
    patterns = [
        rf"\b{escaped}\b",
        rf"Пункт\s+{escaped}",
        rf"п\.\s*{escaped}",
        rf"п\s+{escaped}",
    ]
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def tokenize(text: str) -> list[str]:
    """Tokenize."""
    return re.findall(r"[A-Za-zА-Яа-яЁё0-9\.]+", (text or "").lower())


def sentence_split(text: str) -> list[str]:
    """Sentence split."""
    parts = re.split(r"(?<=[.!?…])\s+|\n+", text or "")
    return [p.strip() for p in parts if p and p.strip()]


def groundedness_score(answer: str, contexts: list[str]) -> dict[str, Any]:
    """
    Эвристика: доля содержательных предложений ответа, у которых
    ≥30% токенов (длиной >2) встречаются в объединённом контексте.
    Пустой ответ / отказ без опоры на контекст → 0.
    """
    ctx = " ".join(contexts or [])
    ctx_toks = set(t for t in tokenize(ctx) if len(t) > 2)
    sents = sentence_split(answer)
    if not sents:
        return {"score": 0.0, "supported": 0, "total": 0, "method": "token_overlap"}

    refusal = re.search(
        r"нет (?:в |однозначного ответа)|не\s+найдено|не могу ответить|недостаточно (данных|контекста)|контексте нет",
        answer,
        re.I,
    )
    # Честный отказ при слабом/чужом контексте считаем grounded
    if refusal:
        return {"score": 1.0, "supported": 1, "total": 1, "method": "refusal_ok"}

    supported = 0
    details = []
    for s in sents:
        toks = [t for t in tokenize(s) if len(t) > 2]
        if len(toks) < 3:
            details.append({"sentence": s[:120], "supported": None, "overlap": 0.0})
            continue
        if not ctx_toks:
            details.append({"sentence": s[:120], "supported": False, "overlap": 0.0})
            continue
        ov = sum(1 for t in toks if t in ctx_toks) / len(toks)
        ok = ov >= 0.30
        if ok:
            supported += 1
        details.append({"sentence": s[:120], "supported": ok, "overlap": round(ov, 3)})

    scored = [d for d in details if d["supported"] is not None]
    total = len(scored) or 1
    score = supported / total if scored else 0.0
    return {
        "score": round(score, 3),
        "supported": supported,
        "total": len(scored),
        "method": "token_overlap",
        "sentences": details,
    }


def relevance_score(
    answer: str,
    expected_clause: str,
    contexts: list[str],
    *,
    retrieval_hit5: bool | None,
) -> dict[str, Any]:
    """
    Корректность относительно эталонного пункта:
    - 1.0 если clause упомянут в ответе
    - 0.7 если clause есть в контексте и ответ не пустой / не полный отказ
    - 0.3 если retrieval_hit5 и ответ непустой
    - 0.0 иначе
    """
    if clause_in_text(expected_clause, answer):
        return {"score": 1.0, "reason": "clause_in_answer"}
    ctx_join = "\n".join(contexts)
    has_ctx = clause_in_text(expected_clause, ctx_join)
    nonempty = bool(answer and len(answer.strip()) > 20)
    refusal = bool(
        re.search(
            r"нет (?:в |однозначного ответа)|не\s+найдено|не могу|недостаточно (данных|контекста)|контексте нет",
            answer or "",
            re.I,
        )
    )
    if has_ctx and nonempty and not refusal:
        return {"score": 0.7, "reason": "clause_in_context_answer_ok"}
    if retrieval_hit5 and nonempty and not refusal:
        return {"score": 0.3, "reason": "retrieval_hit5_only"}
    if refusal and not has_ctx and retrieval_hit5 is False:
        return {"score": 0.5, "reason": "honest_refusal_miss"}
    return {"score": 0.0, "reason": "no_clause_signal"}


def load_clause_index(chunked_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Clause → список чанков {text, metadata, id}."""
    index: dict[str, list[dict[str, Any]]] = {}
    if not chunked_dir.is_dir():
        return index
    for path in sorted(chunked_dir.glob("*.jsonl")):
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                obj = json.loads(line)
                meta = obj.get("metadata") or {}
                clause = (meta.get("Clause") or "").strip()
                if not clause:
                    continue
                rec = {
                    "id": obj.get("id"),
                    "text": obj.get("content") or "",
                    "chapter": meta.get("Chapter") or meta.get("Section") or "",
                    "clause": clause,
                    "source_file": meta.get("source_file"),
                    "score": 1.0,
                }
                index.setdefault(clause, []).append(rec)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"warn: skip {path.name}: {exc}", file=sys.stderr)
    return index


def mock_retrieve_and_answer(
    question: str,
    expected_clause: str,
    clause_index: dict[str, list[dict[str, Any]]],
    *,
    hit5: bool | None,
) -> dict[str, Any]:
    """
    Офлайн-симуляция RAG:
    - если hit5 is False → «промах retrieval»: чужой/пустой контекст, честный отказ
    - если hit5 is True или None → берём эталонный чанк как top-1 и «генерим» ответ с цитатой
    """
    gold = clause_index.get(expected_clause) or []
    if hit5 is False:
        # simulate miss: no gold in top-k
        sources: list[dict[str, Any]] = []
        # pick a distractor if any other clause exists
        for cl, recs in clause_index.items():
            if cl != expected_clause and recs:
                sources = [{**recs[0], "score": 0.55}]
                break
        answer = (
            "В предоставленном контексте нет однозначного ответа на вопрос. "
            "Недостаточно данных для ссылки на нужный пункт ПУЭ."
        )
        return {
            "question": question,
            "answer": answer,
            "sources": sources,
            "model": "mock-miss",
            "mode": "mock",
        }

    if not gold:
        return {
            "question": question,
            "answer": f"Пункт {expected_clause} не найден в локальных chunked JSONL.",
            "sources": [],
            "model": "mock-missing-chunk",
            "mode": "mock",
        }

    top = gold[0]
    snippet = (top["text"] or "").strip()
    if len(snippet) > 400:
        snippet = snippet[:400] + "…"
    answer = (
        f"Согласно п. {expected_clause} ПУЭ: {snippet} "
        f"(см. пункт {expected_clause})."
    )
    sources = [{**top, "score": 0.92}]
    # add up to 2 more same-clause chunks as extra context
    for extra in gold[1:3]:
        sources.append({**extra, "score": 0.8})
    return {
        "question": question,
        "answer": answer,
        "sources": sources,
        "model": "mock-oracle-cite",
        "mode": "mock",
    }


_LIVE_RAG: dict[str, Any] = {
    "config_path": None,
    "e5_query_prefix": False,
    "rerank_enabled": False,
}


def live_answer(question: str) -> dict[str, Any]:
    """Live answer."""
    import time

    from src.rag.rag_service import answer as rag_answer, close_rag_session

    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            result = rag_answer(
                question,
                reuse_rag=True,
                config_path=_LIVE_RAG["config_path"],
                e5_query_prefix=bool(_LIVE_RAG["e5_query_prefix"]),
                rerank_enabled=bool(_LIVE_RAG["rerank_enabled"]),
            )
            result["mode"] = "live"
            return result
        except RuntimeError as exc:
            last_exc = exc
            close_rag_session()
            if attempt == 0 and "Milvus" in str(exc):
                time.sleep(5)
                continue
            raise
    raise last_exc or RuntimeError("live_answer failed")


def score_one(
    *,
    question: str,
    expected_clause: str,
    answer: str,
    sources: list[dict[str, Any]],
    retrieval_hit5: bool | None,
    retrieval_hit1: bool | None = None,
    retrieval_hit3: bool | None = None,
) -> dict[str, Any]:
    """Score one."""
    contexts = [(s.get("text") or "") for s in sources]
    cite_answer = clause_in_text(expected_clause, answer)
    cite_context = any(clause_in_text(expected_clause, c) for c in contexts)
    ground = groundedness_score(answer, contexts)
    rel = relevance_score(
        answer, expected_clause, contexts, retrieval_hit5=retrieval_hit5
    )
    return {
        "citation_in_answer": cite_answer,
        "citation_in_context": cite_context,
        "citation": cite_answer or cite_context,
        "groundedness": ground["score"],
        "groundedness_detail": {
            "supported": ground["supported"],
            "total": ground["total"],
            "method": ground["method"],
        },
        "relevance": rel["score"],
        "relevance_reason": rel["reason"],
        "retrieval_hit1": retrieval_hit1,
        "retrieval_hit3": retrieval_hit3,
        "retrieval_hit5": retrieval_hit5,
    }


def try_llm_judge(answer: str, contexts: list[str], question: str) -> dict[str, Any] | None:
    """Опциональный LLM-judge через Ollama (если доступен)."""
    try:
        from src.rag.ollama_client import OllamaClient
    except Exception:
        return None
    client = OllamaClient()
    if not client.health():
        return None
    ctx = "\n\n".join(contexts)[:3500]
    prompt = (
        "Оцени groundedness ответа помощника по шкале 0..1. "
        "1 = все утверждения опираются только на КОНТЕКСТ; 0 = выдумка.\n"
        f"ВОПРОС: {question}\n\nКОНТЕКСТ:\n{ctx}\n\nОТВЕТ:\n{answer}\n\n"
        "Верни только число от 0 до 1."
    )
    try:
        raw = client.generate(prompt, system="Ты строгий оценщик RAG. Отвечай одним числом.")
        m = re.search(r"0?\.\d+|1(?:\.0+)?|0", raw.replace(",", "."))
        if not m:
            return {"raw": raw[:200], "score": None}
        return {"score": float(m.group(0)), "raw": raw[:200], "model": client.config.model}
    except Exception as exc:
        return {"error": str(exc)}


def milvus_up() -> bool:
    """Milvus up."""
    try:
        from multimodal_rag import check_vector_db_server
        from runtime_config import load_runtime_config

        cfg = load_runtime_config()
        vdb = cfg["vector_db"]
        return bool(check_vector_db_server(vdb["host"], str(vdb["port"])))
    except Exception:
        return False


def ollama_up() -> bool:
    """Ollama up."""
    try:
        from src.rag.ollama_client import OllamaClient

        return OllamaClient().health()
    except Exception:
        return False


def aggregate(details: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate."""
    n = len(details) or 1
    cite = sum(1 for d in details if d["scores"]["citation"])
    cite_ans = sum(1 for d in details if d["scores"]["citation_in_answer"])
    cite_ctx = sum(1 for d in details if d["scores"]["citation_in_context"])
    ground = sum(d["scores"]["groundedness"] for d in details) / n
    rel = sum(d["scores"]["relevance"] for d in details) / n
    durations = [
        float(d["duration_sec"])
        for d in details
        if d.get("duration_sec") is not None
    ]
    dur_avg = round(sum(durations) / len(durations), 2) if durations else None
    return {
        "n_questions": len(details),
        "citation_rate": round(100.0 * cite / n, 1),
        "citation_in_answer_rate": round(100.0 * cite_ans / n, 1),
        "citation_in_context_rate": round(100.0 * cite_ctx / n, 1),
        "groundedness_avg": round(ground, 3),
        "relevance_avg": round(rel, 3),
        "duration_avg_sec": dur_avg,
        "llm_judge_avg": None,
    }


def _write_eval_json(
    *,
    out_path: Path,
    mode: str,
    mode_eff: str,
    blockers: list[str],
    hitk_map: dict[Any, dict[str, bool]],
    details: list[dict[str, Any]],
    llm_scores: list[float],
    partial: bool = False,
) -> None:
    metrics = aggregate(details)
    if llm_scores:
        metrics["llm_judge_avg"] = round(sum(llm_scores) / len(llm_scores), 3)
    if partial:
        metrics["partial_run"] = True
    out = {
        "evaluated_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
        "mode_requested": mode,
        "mode_effective": mode_eff,
        "source": "eval_rag_generation.py",
        "questions_path": str(QUESTIONS_PATH.relative_to(ROOT)),
        "hitk_aligned": bool(hitk_map),
        "blockers": blockers,
        "metrics": metrics,
        "details": details,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")


def run_eval(
    *,
    mode: str,
    limit: int | None,
    start_id: int | None,
    out_path: Path,
    use_llm_judge: bool,
    use_hitk: bool,
    hitk_path: Path | None = None,
    config_path: Path | None = None,
    e5_query_prefix: bool = False,
    rerank_enabled: bool = False,
) -> dict[str, Any]:
    """Запуск: eval."""
    if not QUESTIONS_PATH.is_file():
        raise RuntimeError(f"Нет файла вопросов: {QUESTIONS_PATH}")

    from eval_questions_io import load_eval_questions  # noqa: E402
    from stage4_console import log_run_start, opening_stage_banner, progress_line  # noqa: E402

    questions = load_eval_questions(QUESTIONS_PATH)
    if start_id is not None:
        questions = [q for q in questions if int(q.get("id", 0)) >= start_id]
    if limit is not None:
        questions = questions[:limit]

    qpath = QUESTIONS_PATH.name
    log_run_start(
        "eval_rag_generation.py",
        mode=mode,
        questions_file=qpath,
        out_json=str(out_path.name),
    )
    opening_stage_banner(
        "Оценка generation (citation / groundedness / relevance)",
        detail=(
            f"режим {mode}, {len(questions)} вопросов, реестр {qpath}"
            + (", LLM-judge" if use_llm_judge else "")
        ),
    )

    _LIVE_RAG["config_path"] = config_path
    _LIVE_RAG["e5_query_prefix"] = e5_query_prefix
    _LIVE_RAG["rerank_enabled"] = rerank_enabled
    hitk_file = hitk_path or HITK_JSON
    hitk_map: dict[Any, dict[str, bool]] = (
        load_hitk_map(hitk_file) if use_hitk else {}
    )

    mode_eff = mode
    blockers: list[str] = []
    if mode == "live":
        m_ok, o_ok = milvus_up(), ollama_up()
        if not m_ok:
            blockers.append(
                "Milvus недоступен (localhost:19530). "
                "Запустите: python scripts/infra_start_system/start_milvus.py; "
                "диагностика: python scripts/infra_start_system/start_milvus_logs.py"
            )
        if not o_ok:
            blockers.append("Ollama недоступен (localhost:11434). Запустите: python scripts/infra_start_system/start_ollama.py --pull")
        if blockers:
            print("LIVE недоступен, переключаюсь на mock:\n  - " + "\n  - ".join(blockers))
            mode_eff = "mock"

    clause_index: dict[str, list[dict[str, Any]]] = {}
    if mode_eff in ("mock", "dry-run"):
        clause_index = load_clause_index(CHUNKED_DIR)
        print(f"Индекс Clause из chunked: {len(clause_index)} пунктов")

    details: list[dict[str, Any]] = []
    llm_scores: list[float] = []
    n_q = len(questions)

    try:
        for i, item in enumerate(questions, start=1):
            qid = item.get("id")
            q = item["query"]
            expected = item["expected_clause"]
            hit1, hit3, hit5 = hitk_triple(hitk_map, qid)

            t0 = time.perf_counter()
            if mode_eff == "live":
                try:
                    result = live_answer(q)
                except Exception as exc:
                    result = {
                        "question": q,
                        "answer": "",
                        "sources": [],
                        "model": None,
                        "mode": "live-error",
                        "error": str(exc),
                    }
            else:
                result = mock_retrieve_and_answer(
                    q, expected, clause_index, hit5=hit5
                )
            rag_duration_sec = round(time.perf_counter() - t0, 3)

            answer = result.get("answer") or ""
            sources = result.get("sources") or []
            scores = score_one(
                question=q,
                expected_clause=expected,
                answer=answer,
                sources=sources,
                retrieval_hit5=hit5,
                retrieval_hit1=hit1,
                retrieval_hit3=hit3,
            )

            llm_j = None
            if use_llm_judge and mode_eff == "live":
                llm_j = try_llm_judge(answer, [s.get("text") or "" for s in sources], q)
                if llm_j and isinstance(llm_j.get("score"), (int, float)):
                    llm_scores.append(float(llm_j["score"]))

            duration_sec = round(time.perf_counter() - t0, 3)

            if not details:
                log_generation_progress_header(hitk_aligned=bool(hitk_map))
            details.append(
                {
                    "id": qid,
                    "query": q,
                    "expected_clause": expected,
                    "model": result.get("model"),
                    "mode": result.get("mode", mode_eff),
                    "answer_preview": answer[:400],
                    "n_sources": len(sources),
                    "scores": scores,
                    "llm_judge": llm_j,
                    "error": result.get("error"),
                    "rag_duration_sec": rag_duration_sec,
                    "duration_sec": duration_sec,
                }
            )
            progress_line(
                f"[{i}/{n_q}] id={qid} cite={scores['citation']} "
                f"g={scores['groundedness']:.2f} r={scores['relevance']:.2f} "
                f"hit1={hit1} hit3={hit3} hit5={hit5} "
                f"t={duration_sec:.2f}s | {expected}"
            )
            _write_eval_json(
                out_path=out_path,
                mode=mode,
                mode_eff=mode_eff,
                blockers=blockers,
                hitk_map=hitk_map,
                details=details,
                llm_scores=llm_scores,
                partial=True,
            )
    finally:
        if mode_eff == "live":
            try:
                from src.rag.rag_service import close_rag_session

                close_rag_session()
            except Exception:
                pass

    _write_eval_json(
        out_path=out_path,
        mode=mode,
        mode_eff=mode_eff,
        blockers=blockers,
        hitk_map=hitk_map,
        details=details,
        llm_scores=llm_scores,
        partial=False,
    )
    out = json.loads(out_path.read_text(encoding="utf-8"))
    metrics = out["metrics"]
    from stage4_console import log_run_end  # noqa: E402

    log_run_end(
        "eval_rag_generation.py",
        note=f"mode={out.get('mode_effective')}, citation={metrics.get('citation_rate_pct')}%",
    )
    print(f"\nМетрики: {json.dumps(metrics, ensure_ascii=False)}")
    print(f"Результаты: {out_path}")
    return out


def main() -> None:
    """Точка входа CLI."""
    parser = argparse.ArgumentParser(description="Eval RAG generation/citation/groundedness")
    parser.add_argument(
        "--mode",
        choices=("live", "mock", "dry-run"),
        default="live",
        help="live=Milvus+Ollama; mock/dry-run=офлайн по chunked (+hit@k)",
    )
    parser.add_argument("--limit", type=int, default=None, help="Ограничить число вопросов")
    parser.add_argument(
        "--start-id",
        type=int,
        default=None,
        help="Начать с вопроса с id >= N (для дозапуска после сбоя)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Путь JSON (по умолчанию scripts/stage4_eval/results/generation/stage4_gen_eval_results.json)",
    )
    parser.add_argument(
        "--hitk",
        type=Path,
        default=None,
        help="JSON Hit@k для hit1/hit3/hit5 (по умолчанию stage4_hitk_results.json)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Runtime JSON вместо config/rag_runtime.json (для коллекции E5)",
    )
    parser.add_argument(
        "--e5-query-prefix",
        action="store_true",
        help="Кодировать запрос как «query: …» (коллекция diplom_multimodal_e5)",
    )
    parser.add_argument(
        "--rerank",
        action="store_true",
        help="После ANN: cross-encoder top-20 → 5 (коллекция diplom_multimodal_e5_rerank)",
    )
    parser.add_argument(
        "--no-hitk",
        action="store_true",
        help="Не выравнивать mock по stage4_hitk_results.json",
    )
    parser.add_argument(
        "--llm-judge",
        action="store_true",
        help="Доп. оценка groundedness через Ollama (только live)",
    )
    args = parser.parse_args()
    out = args.out or DEFAULT_OUT
    try:
        run_eval(
            mode=args.mode,
            limit=args.limit,
            start_id=args.start_id,
            out_path=out,
            use_llm_judge=args.llm_judge,
            use_hitk=not args.no_hitk,
            hitk_path=args.hitk,
            config_path=args.config,
            e5_query_prefix=args.e5_query_prefix,
            rerank_enabled=args.rerank,
        )
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
