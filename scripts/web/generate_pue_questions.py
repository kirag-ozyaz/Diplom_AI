"""Генератор тестовых вопросов на лету на основе реальных пунктов ПУЭ через Ollama.

Вопросы формулируются с точки зрения инженера-энергетика и специалиста по охране труда
и сохраняются в текстовый файл (по одному вопросу в строке), готовый для test_bot_web.py.

Пример запуска:
    .\\.venv\\Scripts\\python.exe scripts\\web\\generate_pue_questions.py --count 10 --out logs\\bot_web_tests\\questions.txt
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_CHUNKS_DIR = ROOT_DIR / "V2" / "data" / "chunked_merged_manual"

GENERATOR_SYSTEM_PROMPT = (
    "Ты главный энергетик предприятия и специалист по охране труда при эксплуатации электроустановок. "
    "На основе приведённого фрагмента ПУЭ сформулируй ОДИН практический, технически грамотный вопрос, "
    "который реально возникает при проектировании, эксплуатации, испытаниях или обеспечении "
    "электробезопасности и охраны труда. "
    "Требования к вопросу:\n"
    "1. Вопрос должен иметь точный ответ в приведённом фрагменте ПУЭ.\n"
    "2. Используй профессиональную терминологию энергетика и специалиста по ОТ.\n"
    "3. Выведи ТОЛЬКО текст самого вопроса в одну строку — без нумерации, кавычек, префиксов и пояснений."
)


def sample_pue_chunks(
    chunks_dir: Path,
    count: int,
    seed: int | None = None,
) -> list[dict[str, Any]]:
    """Отбирает случайные содержательные фрагменты ПУЭ из разных разделов."""
    if not chunks_dir.exists():
        raise FileNotFoundError(f"Каталог с чанками ПУЭ не найден: {chunks_dir}")

    rng = random.Random(seed)
    files = sorted(chunks_dir.glob("*.chunked.jsonl"))
    if not files:
        raise FileNotFoundError(f"В {chunks_dir} не найдено файлов *.chunked.jsonl")

    rng.shuffle(files)
    candidates_by_file: list[list[dict[str, Any]]] = []
    for fpath in files:
        rows: list[dict[str, Any]] = []
        with fpath.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                meta = obj.get("metadata") or {}
                clause = str(meta.get("Clause") or "").strip()
                content = str(obj.get("content") or "").strip()
                if (
                    meta.get("fragment_kind") == "clause"
                    and clause
                    and 180 <= len(content) <= 4000
                ):
                    rows.append({"clause": clause, "content": content})
        if rows:
            candidates_by_file.append(rows)

    if not candidates_by_file:
        raise RuntimeError("Не найдено подходящих пунктов ПУЭ для генерации вопросов.")

    selected: list[dict[str, Any]] = []
    used_clauses: set[str] = set()
    file_idx = 0
    attempts = 0
    max_attempts = count * 10 + 50
    while len(selected) < count and attempts < max_attempts:
        attempts += 1
        bucket = candidates_by_file[file_idx % len(candidates_by_file)]
        file_idx += 1
        item = rng.choice(bucket)
        if item["clause"] in used_clauses and attempts < max_attempts // 2:
            continue
        used_clauses.add(item["clause"])
        selected.append(item)

    return selected


def _clean_question_line(raw: str) -> str:
    line = raw.strip().splitlines()[0].strip() if raw.strip() else ""
    line = re.sub(r"^\d+[\.\)]\s*", "", line)
    line = line.strip("«»\"'` ")
    if line and not line.endswith("?"):
        line += "?"
    return line


def generate_questions_from_pue(
    count: int = 10,
    out_path: Path | None = None,
    chunks_dir: Path = DEFAULT_CHUNKS_DIR,
    ollama_url: str | None = None,
    model_name: str | None = None,
    seed: int | None = None,
) -> tuple[list[str], Path]:
    """Генерирует вопросы на лету через Ollama по реальным пунктам ПУЭ и сохраняет в файл."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)

    ollama_url = (ollama_url or os.getenv("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
    model_name = model_name or os.getenv("OLLAMA_MODEL") or "qwen2.5:14b-instruct-q4_K_M"

    if out_path is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = ROOT_DIR / "logs" / "bot_web_tests" / f"questions_{ts}.txt"

    chunks = sample_pue_chunks(chunks_dir, count=count, seed=seed)
    questions: list[str] = []
    meta_lines: list[str] = [
        f"# Сгенерированные вопросы по ПУЭ ({datetime.now().strftime('%Y-%m-%d %H:%M:%S')})",
        f"# Модель: {model_name} | Количество: {len(chunks)}",
        "",
    ]

    for idx, ch in enumerate(chunks, start=1):
        include_clause = (idx % 3 == 0)  # каждый 3-й вопрос — с явным номером пункта, остальные — практические смысловые
        style_hint = (
            f"Упомяни в вопросе номер пункта п. {ch['clause']} ПУЭ."
            if include_clause
            else "НЕ указывай номер пункта ПУЭ в вопросе — задай вопрос по сути требования, как на практике спрашивает энергетик или инженер по охране труда."
        )
        prompt = (
            f"Пункт ПУЭ ({ch['clause']}):\n{ch['content'][:2500]}\n\n"
            f"{style_hint}\nВопрос:"
        )
        payload = json.dumps(
            {
                "model": model_name,
                "system": GENERATOR_SYSTEM_PROMPT,
                "prompt": prompt,
                "stream": False,
                "keep_alive": "30m",
                "options": {"temperature": 0.4, "num_predict": 140, "num_ctx": 4096},
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            f"{ollama_url}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        question = _clean_question_line(data.get("response", ""))
        if not question:
            question = f"Какие требования безопасности и эксплуатации устанавливает п. {ch['clause']} ПУЭ?"
        questions.append(question)
        meta_lines.append(f"# [источник: п. {ch['clause']}]")
        meta_lines.append(question)
        print(f"[Генерация {idx}/{len(chunks)} | п. {ch['clause']}] {question}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(meta_lines) + "\n", encoding="utf-8")
    print(f"Вопросы сохранены в файл: {out_path}")
    return questions, out_path


def parse_args() -> argparse.Namespace:
    """Разбор: args."""
    parser = argparse.ArgumentParser(
        description="Генерация вопросов на лету на основании ПУЭ (энергетик / охрана труда)."
    )
    parser.add_argument("--count", type=int, default=10, help="Сколько вопросов сгенерировать (по умолчанию 10).")
    parser.add_argument("--out", type=Path, default=None, help="Куда сохранить файл с вопросами (.txt).")
    parser.add_argument("--seed", type=int, default=None, help="Seed для воспроизводимой выборки пунктов ПУЭ.")
    return parser.parse_args()


def main() -> int:
    """Точка входа CLI."""
    args = parse_args()
    generate_questions_from_pue(count=args.count, out_path=args.out, seed=args.seed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
