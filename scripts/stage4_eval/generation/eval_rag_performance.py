"""
Этап 4: эксплуатационные метрики RAG-контура (задержка, TTFT, пропускная способность).

Контрольные вопросы — реестр eval_questions.json (300 записей).
Результат: scripts/stage4_eval/results/generation/stage4_performance_metrics.json
"""

import argparse
import os
import sys
import time
import json
import statistics
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from _bootstrap import setup_paths  # noqa: E402

ROOT = setup_paths()
from report_paths import (  # noqa: E402
    STAGE4_PERF_METRICS,
    STAGE4_QUESTIONS,
    ensure_stage4_result_dirs,
    rel_from_root,
)

CONFIG_PATH = ROOT / "config" / "rag_runtime.json"
QUESTIONS_PATH = STAGE4_QUESTIONS


def resolve_under_root(raw: str | None, default: Path) -> Path:
    """Resolve under root."""
    if not raw:
        return default
    path = Path(raw)
    return path if path.is_absolute() else ROOT / path


def load_config(config_path: Path | None = None):
    """Загрузка: config."""
    path = config_path or CONFIG_PATH
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "ollama": {"host": "http://localhost:11434", "model": "qwen2.5:3b"},
        "vector_db": {"host": "localhost", "port": 19530}
    }


def load_questions():
    """Загрузка: questions."""
    if QUESTIONS_PATH.exists():
        from eval_questions_io import load_eval_questions  # noqa: E402

        return load_eval_questions(QUESTIONS_PATH)
    return [{"id": 1, "query": "Какие требования предъявляются к заземлению электроустановок?"}]


def measure_single_stream_request(ollama_host: str, model: str, prompt: str):
    """Measure single stream request."""
    url = f"{ollama_host}/api/generate"
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": True
    }
    
    start_time = time.perf_counter()
    first_token_time = None
    tokens_count = 0
    full_text = ""

    try:
        response = requests.post(url, json=payload, stream=True, timeout=60)
        response.raise_for_status()

        for line in response.iter_lines():
            if not line:
                continue
            chunk = json.loads(line.decode("utf-8"))
            if not first_token_time:
                first_token_time = time.perf_counter()
            
            if "response" in chunk:
                full_text += chunk["response"]
                tokens_count += 1
            
            if chunk.get("done", False):
                if "eval_count" in chunk and chunk["eval_count"] > 0:
                    tokens_count = chunk["eval_count"]

        end_time = time.perf_counter()
        
        ttft = (first_token_time - start_time) if first_token_time else (end_time - start_time)
        total_latency = end_time - start_time
        gen_duration = (end_time - first_token_time) if (first_token_time and end_time > first_token_time) else total_latency
        tps = (tokens_count / gen_duration) if gen_duration > 0 else 0.0

        return {
            "success": True,
            "ttft_sec": round(ttft, 4),
            "total_latency_sec": round(total_latency, 4),
            "tps": round(tps, 2),
            "tokens_generated": tokens_count,
            "error": None
        }

    except Exception as e:
        return {
            "success": False,
            "ttft_sec": 0.0,
            "total_latency_sec": round(time.perf_counter() - start_time, 4),
            "tps": 0.0,
            "tokens_generated": 0,
            "error": str(e)
        }


def log_performance_legends(concurrency: int = 3) -> None:
    """Баннер и [*] перед строками [n/N] id=… (как у generation)."""
    from stage4_console import log_line, stage_banner  # noqa: E402

    log_line(
        f"[*] Режим: к Ollama одновременно до {concurrency} запросов "
        f"(параллельность {concurrency})"
    )
    log_line(
        "[*] TPS — скорость decode модели; "
        "Latency avg / p95 / p99 — полное время ответа Ollama на упрощённый промпт; "
        f"RPS, availability — пропускная способность при параллельности {concurrency}"
    )
    stage_banner("Прогресс нагрузочного теста", step="")
    log_line(
        "[*] TTFT(1-й токен) — время до первого токена; "
        "latency — полное время одного запроса; "
        "TPS — токенов/с на этапе генерации (в строке прогресса)"
    )


def run_load_test(questions, cfg, concurrency=3):
    """Запуск: load test."""
    from stage4_console import progress_line  # noqa: E402

    total = len(questions)
    ollama_cfg = cfg.get("ollama", {})
    host = ollama_cfg.get("host", "http://localhost:11434")
    model = ollama_cfg.get("model", "qwen2.5:3b")

    log_performance_legends(concurrency=concurrency)

    def task(q_item):
        """Task."""
        q = q_item.get("query") or q_item.get("question", "")
        prompt = f"Контекст: Правила устройства электроустановок.\nВопрос: {q}\nОтвет:"
        return measure_single_stream_request(host, model, prompt)

    results = []
    ok_count = 0
    err_count = 0
    done = 0

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        future_to_q = {executor.submit(task, q): q for q in questions}
        for future in as_completed(future_to_q):
            q_item = future_to_q[future]
            r = future.result()
            results.append(r)
            done += 1
            q_id = q_item.get("id", done)
            if r["success"]:
                ok_count += 1
                progress_line(
                    f"  [{done}/{total}] id={q_id}: OK — "
                    f"TTFT(1-й токен) {r['ttft_sec']} с, latency {r['total_latency_sec']} с, "
                    f"TPS {r['tps']}"
                )
            else:
                err_count += 1
                err = (r.get("error") or "неизвестная ошибка")[:120]
                progress_line(f"  [{done}/{total}] id={q_id}: ОШИБКА — {err}")

    progress_line(
        f"[+] Нагрузочный тест: успешно {ok_count} из {total}, ошибок {err_count}"
    )

    successful_requests = [r for r in results if r["success"]]

    latencies = [r["total_latency_sec"] for r in successful_requests]
    ttfts = [r["ttft_sec"] for r in successful_requests]
    tps_list = [r["tps"] for r in successful_requests]
    total_tokens = sum(r["tokens_generated"] for r in successful_requests)

    availability = (len(successful_requests) / len(questions)) * 100 if questions else 0.0
    total_duration = sum(latencies) / concurrency if latencies else 1.0
    rps = len(questions) / total_duration if total_duration > 0 else 0.0

    latencies_sorted = sorted(latencies) if latencies else [0]
    def percentile(data, p):
        """Percentile."""
        idx = int(len(data) * p)
        return data[min(idx, len(data) - 1)]

    summary = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total_requests": len(questions),
        "successful_requests": len(successful_requests),
        "failed_requests": len(questions) - len(successful_requests),
        "concurrency": concurrency,
        "rps": round(rps, 2),
        "availability_pct": round(availability, 2),
        "metrics": {
            "ttft_avg_sec": round(statistics.mean(ttfts), 4) if ttfts else 0.0,
            "tps_avg": round(statistics.mean(tps_list), 2) if tps_list else 0.0,
            "latency_avg_sec": round(statistics.mean(latencies), 4) if latencies else 0.0,
            "latency_p50_sec": round(percentile(latencies_sorted, 0.50), 4),
            "latency_p95_sec": round(percentile(latencies_sorted, 0.95), 4),
            "latency_p99_sec": round(percentile(latencies_sorted, 0.99), 4),
            "total_tokens_generated": total_tokens,
            "cost_usd_est": 0.0
        }
    }

    return summary


def main():
    """Точка входа CLI."""
    from stage4_console import log_run_start, log_run_end, opening_stage_banner  # noqa: E402

    parser = argparse.ArgumentParser(description="Нагрузочный тест Ollama для этапа 4")
    parser.add_argument("--config", default=None, help="rag_runtime JSON; по умолчанию config/rag_runtime.json")
    parser.add_argument("--out", default=None, help="JSON результата; по умолчанию stage4_performance_metrics.json")
    args = parser.parse_args()
    config_path = resolve_under_root(args.config, CONFIG_PATH)
    out_file = resolve_under_root(args.out, STAGE4_PERF_METRICS)

    log_run_start("eval_rag_performance.py", out_json=out_file.name)
    cfg = load_config(config_path)
    questions = load_questions()
    total = len(questions)
    ollama_cfg = cfg.get("ollama", {})
    host = ollama_cfg.get("host", "http://localhost:11434")
    model = ollama_cfg.get("model", "qwen2.5:3b")

    opening_stage_banner(
        "Оценка производительности и нагрузочное тестирование",
        step=os.environ.get("STAGE4_BANNER_STEP") or "[1/2]",
        detail=(
            f"нагрузочный тест — {total} вопросов, "
            f"к Ollama одновременно до 3 запросов (параллельность 3); "
            f"TTFT (Time To First Token — время до первого токена), TPS, latency; "
            f"Ollama {model} @ {host}"
        ),
    )

    summary = run_load_test(questions, cfg, concurrency=3)
    summary["source"] = "eval_rag_performance.py"
    summary["config_path"] = rel_from_root(config_path)
    summary["questions_path"] = rel_from_root(QUESTIONS_PATH)
    summary["pipeline_note"] = (
        "Нагрузочный тест Ollama (упрощённый промпт); не latency полного RAG (Milvus+LLM)."
    )

    ensure_stage4_result_dirs()
    out_file.parent.mkdir(parents=True, exist_ok=True)

    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print("\n" + "="*60)
    print(" РЕЗУЛЬТАТЫ ЭКСПЛУАТАЦИОННЫХ И НАГРУЗОЧНЫХ МЕТРИК RAG")
    print("="*60)
    print(f" • Процент успешности (Availability) : {summary['availability_pct']}%")
    print(f" • Производительность (RPS)           : {summary['rps']} req/sec")
    print(f" • Время до 1-го токена (TTFT Avg)   : {summary['metrics']['ttft_avg_sec']} сек")
    print(f" • Скорость генерации (TPS Avg)       : {summary['metrics']['tps_avg']} ток/сек")
    print(f" • Средняя задержка (Latency Avg)     : {summary['metrics']['latency_avg_sec']} сек")
    print(f" • Задержка P95 / P99                 : {summary['metrics']['latency_p95_sec']}s / {summary['metrics']['latency_p99_sec']}s")
    print(f" • Всего сгенерировано токенов        : {summary['metrics']['total_tokens_generated']}")
    print(f"\n[+] Метрики сохранены в: {out_file.resolve()}")
    log_run_end(
        "eval_rag_performance.py",
        note=f"availability={summary['availability_pct']}%, RPS={summary['rps']}",
    )


if __name__ == "__main__":
    main()