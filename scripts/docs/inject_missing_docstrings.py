#!/usr/bin/env python3
"""Добавляет краткие русские docstring публичным class/def без описания (код проекта, не .venv)."""
from __future__ import annotations

import argparse
import ast
import pathlib
import re
import textwrap

SKIP_DIRS = {".venv", "node_modules", "__pycache__", ".git"}

# Имя символа → текст (глобально по проекту)
COMMON: dict[str, str] = {
    "main": "Точка входа CLI.",
    "entrypoint": "Точка входа скрипта (совместимость с run_pipeline).",
    "require": "Проверка условия; при нарушении — ValueError.",
    "ensure": "Проверка условия; при нарушении — исключение домена.",
    "sha": "SHA256 hex от строки или байтов.",
    "stable": "Каноническая JSON-сериализация для хеширования.",
    "read_json": "Чтение JSON (UTF-8, с поддержкой BOM).",
    "write_json": "Запись JSON UTF-8.",
    "within": "Проверка, что путь лежит внутри разрешённого корня.",
    "bootstrap": "Находит корень V2/проекта и настраивает sys.path.",
    "setUp": "Подготовка данных перед тестом.",
    "tearDown": "Очистка после теста.",
}

# path suffix → имя → текст
BY_FILE: dict[str, dict[str, str]] = {
    "scripts/convert_chunked_V0_to_V2/core.py": {
        "project_path": "Путь внутри project-root.",
        "basename": "Нормализованное имя файла без расширения.",
        "read_rows": "Читает все JSONL в каталоге с валидацией id/content.",
        "references": "Итератор ссылок на ресурсы в Markdown/HTML.",
        "external_target": "True для http/mailto/data/якорей — не копируются как файлы.",
        "resource_path": "Разрешает локальный путь ресурса относительно JSONL.",
        "asset_target": "Относительный путь assets/<sha>.ext для скопированного файла.",
        "relink": "Копирует ресурсы и заменяет ссылки в тексте.",
        "apply_edits": "Применяет правки ссылок к тексту с конца (без пересечений).",
        "split_lossless": "Делит длинный текст на части под лимит байт UTF-8.",
        "snapshot": "Архивирует входные JSONL и ресурсы в _audit/inputs.",
        "document_index": "Индекс документов и scope по корпусу V2.",
        "converted_meta": "Metadata V2 для строки legacy JSONL.",
        "emitted_parts": "Разбивает текст на чанки с id v2_<sha>.",
        "add_record": "Запись аудита происхождения одной строки.",
        "save_rows": "Пишет chunked JSONL по source_file.",
        "finish": "Сохраняет чанки и report.json с хешами.",
        "publish": "Атомарно выносит результат в output без перезаписи входа.",
        "convert": "Импорт V0 JSONL в кандидаты V2.",
        "group_rows": "Группировка по документу, scope и пункту.",
        "merge": "План или apply слияния V0 и V2.",
        "check": "Проверка целостности снимка convert/merge.",
    },
    "scripts/import_extracted_to_V2/preservation.py": {
        "check": "Техническая проверка импортированного корпуса.",
        "publish": "Атомарная публикация результата импорта.",
        "group_rows": "Группировка чанков по документу и пункту.",
    },
}


def _guess(name: str, is_class: bool, rel: str) -> str:
    if name in COMMON:
        return COMMON[name]
    file_map = BY_FILE.get(rel.replace("\\", "/"), {})
    if name in file_map:
        return file_map[name]
    if is_class:
        return f"Класс {name}."
    if name.startswith("test_"):
        return "Тестовый сценарий."
    if rel.endswith("test_v3.py") or "/tests/" in rel:
        if name.startswith("test"):
            return "Проверка ожидаемого поведения."
    words = name.replace("_", " ")
    if name.startswith("load_"):
        return f"Загрузка: {words[5:]}."
    if name.startswith("write_"):
        return f"Запись: {words[6:]}."
    if name.startswith("read_"):
        return f"Чтение: {words[5:]}."
    if name.startswith("run_"):
        return f"Запуск: {words[4:]}."
    if name.startswith("eval_"):
        return f"Оценка: {words[5:]}."
    if name.startswith("parse_"):
        return f"Разбор: {words[6:]}."
    if name.startswith("build_"):
        return f"Сборка: {words[6:]}."
    if name.startswith("get_"):
        return f"Возвращает: {words[4:]}."
    if name.startswith("is_"):
        return f"Проверка: {words[3:]}."
    return f"{words.capitalize()}."


def _iter_defs(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef]:
    out: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = []

    class V(ast.NodeVisitor):
        """Класс V."""
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            """Visit functiondef."""
            out.append(node)
            self.generic_visit(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            """Visit asyncfunctiondef."""
            out.append(node)
            self.generic_visit(node)

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            """Visit classdef."""
            out.append(node)
            self.generic_visit(node)

    V().visit(tree)
    return out


def process_file(path: pathlib.Path, *, dry_run: bool) -> int:
    """Process file."""
    try:
        source = path.read_text(encoding="utf-8-sig")
    except OSError:
        return 0
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return 0
    rel = path.as_posix()
    if rel.startswith("./"):
        rel = rel[2:]
    lines = source.splitlines(keepends=True)
    inserts: list[tuple[int, str]] = []

    for node in _iter_defs(tree):
        if node.name.startswith("_"):
            continue
        if ast.get_docstring(node) is not None:
            continue
        doc = _guess(node.name, isinstance(node, ast.ClassDef), rel)
        # Однострочные def (тело на той же строке): вставляем сразу после заголовка функции.
        if (
            node.body
            and node.body[0].lineno == node.lineno
            and len(node.body) == 1
            and isinstance(node.body[0], ast.Expr)
        ):
            insert_at = node.lineno
        elif not node.body:
            continue
        else:
            insert_at = node.body[0].lineno - 1
        def_line = lines[node.lineno - 1]
        base_indent = def_line[: len(def_line) - len(def_line.lstrip())]
        indent = base_indent + "    "
        doc_block = "".join(f'{indent}"""{doc}"""\n' for _ in [0])
        inserts.append((insert_at, doc_block))

    if not inserts:
        return 0
    for insert_at, block in sorted(inserts, key=lambda x: x[0], reverse=True):
        lines.insert(insert_at, block)
    if not dry_run:
        path.write_text("".join(lines), encoding="utf-8")
    return len(inserts)


def add_module_doc(path: pathlib.Path, text: str, *, dry_run: bool) -> bool:
    """Add module doc."""
    try:
        source = path.read_text(encoding="utf-8-sig")
    except OSError:
        return False
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    if ast.get_docstring(tree):
        return False
    lines = source.splitlines(keepends=True)
    i = 0
    if lines and lines[0].startswith("#!"):
        i = 1
    while i < len(lines) and (
        lines[i].startswith("# -*-") or lines[i].strip() == "# -*- coding: utf-8 -*-" or lines[i].startswith("# coding:")
    ):
        i += 1
    if i < len(lines) and lines[i].startswith("from __future__"):
        # insert after future imports
        while i < len(lines) and (lines[i].startswith("from __future__") or lines[i].strip() == ""):
            i += 1
    block = f'"""{text}"""\n'
    if not dry_run:
        lines.insert(i, block)
        path.write_text("".join(lines), encoding="utf-8")
    return True


MODULE_DOCS = {
    "src/preprocessing/Create_chunkeds/trash/md_to_chunked.py": "Устаревшая нарезка MD в чанки (архив, заменён md_to_chunked_2).",
    "src/preprocessing/Create_chunkeds/trash/md_to_chunked_1.py": "Ранняя версия нарезки чанков (архив).",
    "src/preprocessing/Create_mds/trash/docx_to_md_images.py": "Архив: DOCX→MD с картинками (упрощённый вариант).",
    "src/preprocessing/Create_mds/trash/docx_to_md_images_2.py": "Архив: промежуточная версия конвертера DOCX.",
    "src/preprocessing/Create_mds/trash_2/docx_to_md_images_0.py": "Архив: эксперимент конвертации DOCX.",
    "src/preprocessing/Create_mds/trash_2/docx_to_md_images_3.py": "Архив: вариант 3 конвертера DOCX→MD.",
    "src/preprocessing/Create_mds/trash_2/docx_to_md_images_4.py": "Архив: вариант 4 конвертера DOCX→MD.",
    "Этапы/Reports/extract_images.py": "Извлекает вложенные PNG/SVG из ячеек Jupyter-notebook в папку на диске.",
    "src/preprocessing/Create_mds/.ipynb_checkpoints/docx_to_md_images_1-checkpoint.py": "Копия ноутбука/скрипта конвертера DOCX (checkpoint Jupyter, не использовать в пайплайне).",
}


def main() -> int:
    """Точка входа CLI."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--root", default=".")
    args = ap.parse_args()
    root = pathlib.Path(args.root).resolve()
    added_sym = 0
    added_mod = 0
    for p in sorted(root.rglob("*.py")):
        if any(s in p.parts for s in SKIP_DIRS):
            continue
        rel_key = str(p.relative_to(root)).replace("\\", "/")
        try:
            tree = ast.parse(p.read_text(encoding="utf-8-sig"))
        except (SyntaxError, OSError):
            continue
        if not ast.get_docstring(tree):
            if rel_key in MODULE_DOCS:
                if add_module_doc(p, MODULE_DOCS[rel_key], dry_run=args.dry_run):
                    added_mod += 1
            elif "trash" in p.parts or "trash_code" in p.parts:
                title = p.stem.replace("_", " ")
                if add_module_doc(p, f"Архивный скрипт: {title}.", dry_run=args.dry_run):
                    added_mod += 1
        added_sym += process_file(p, dry_run=args.dry_run)
    print(f"module_docstrings: {added_mod}, symbol_docstrings: {added_sym}, dry_run={args.dry_run}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())