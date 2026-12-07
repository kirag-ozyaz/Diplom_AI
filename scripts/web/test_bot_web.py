"""Автоматическое тестирование Telegram-бота через Telegram Web (браузер).

Скрипт открывает Telegram Web в Chrome/Edge с сохраняемым профилем браузера
(авторизация требуется только при первом запуске), отправляет боту список
вопросов, дожидается ответов и сохраняет подробные логи «вопрос — ответ»
в форматах JSONL и Markdown.

Пример запуска:
    .\\.venv\\Scripts\\python.exe scripts\\web\\test_bot_web.py --bot @your_bot
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]

DEFAULT_QUESTIONS = [
    "Что сказано в п. 1.8.16 ПУЭ?",
    "Какие требования предъявляются к заземлению нейтрали трансформаторов в электроустановках до 1 кВ?",
    "Какое допустимое сопротивление заземляющего устройства для подстанций напряжением выше 1 кВ?",
    "Когда допускается не выполнять повторное заземление нулевого рабочего проводника?",
]

TG_WEB_K_URL = "https://web.telegram.org/k/"


def detect_bot_username() -> str | None:
    """Пытается определить @username бота через Telegram Bot API getMe (без вывода токена)."""
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT_DIR / ".env")
        load_dotenv(ROOT_DIR / "src" / "bot" / ".env")
    except Exception:
        pass

    token = (os.getenv("TG_BOT_TOKEN") or os.getenv("TOKEN") or "").strip()
    if not token:
        return None

    try:
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/getMe", timeout=5
        ) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        username = (data.get("result") or {}).get("username")
        return f"@{username}" if username else None
    except Exception:
        return None


def load_questions(path: Path | None) -> list[str]:
    """Загружает вопросы из .json/.txt файла или возвращает набор по умолчанию."""
    if path is None:
        return list(DEFAULT_QUESTIONS)

    if not path.exists():
        raise FileNotFoundError(f"Файл с вопросами не найден: {path}")

    if path.suffix.lower() == ".json":
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            questions = [
                (item.get("question") if isinstance(item, dict) else str(item)).strip()
                for item in raw
            ]
            return [q for q in questions if q]
        raise ValueError("JSON с вопросами должен содержать список строк или объектов {'question': ...}")

    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def _find_composer(page: Any) -> Any | None:
    """Ищет поле ввода сообщения в Telegram Web K."""
    selectors = [
        ".input-message-input[contenteditable='true']",
        "div.input-message-input",
        "div[contenteditable='true'][data-peer-id]",
        "div.composer_rich_textarea[contenteditable='true']",
    ]
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            if loc.count() > 0 and loc.is_visible():
                return loc
        except Exception:
            continue
    return None


def _is_logged_in(page: Any) -> bool:
    """Проверяет, выполнен ли вход в Telegram Web."""
    try:
        auth = page.locator("#auth-pages").first
        if auth.count() > 0 and auth.is_visible():
            return False
        for sel in (".chatlist-container", ".input-search", ".input-message-input"):
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                return True
    except Exception:
        pass
    return False


def wait_for_login(page: Any, timeout_sec: int = 300) -> None:
    """Ожидает авторизации пользователя в Telegram Web."""
    # Даём SPA пару секунд на первичный рендер
    for _ in range(10):
        if _is_logged_in(page):
            return
        try:
            if page.locator("#auth-pages").first.is_visible():
                break
        except Exception:
            pass
        time.sleep(0.5)

    if _is_logged_in(page):
        return

    print(
        "\n[Авторизация] Войдите в Telegram Web в открывшемся окне браузера "
        "(QR-код или номер телефона). Скрипт продолжит работу автоматически..."
    )
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if _is_logged_in(page):
            print("[Авторизация] Вход выполнен.")
            time.sleep(1.5)
            return
        time.sleep(1.0)
    raise TimeoutError(f"Не удалось дождаться авторизации в Telegram Web за {timeout_sec} сек.")


def _try_click_start_button(page: Any) -> None:
    """Нажимает кнопку START / ЗАПУСТИТЬ, если чат с ботом открыт впервые."""
    for btn_sel in (
        "button.chat-input-control-button",
        "button:has-text('START')",
        "button:has-text('Start')",
        "button:has-text('ЗАПУСТИТЬ')",
        "button:has-text('Запустить')",
    ):
        btn = page.locator(btn_sel).first
        try:
            if btn.count() > 0 and btn.is_visible():
                btn.click()
                time.sleep(1.5)
                return
        except Exception:
            pass


def open_bot_chat(page: Any, bot_username: str, timeout_sec: int = 35, debug_dir: Path | None = None) -> Any:
    """Открывает чат с ботом по @username и возвращает локатор поля ввода."""
    clean_name = bot_username.lstrip("@")
    target_url = f"{TG_WEB_K_URL}#@{clean_name}"
    page.goto(target_url, wait_until="domcontentloaded")
    try:
        page.evaluate(f"window.location.hash = '#@{clean_name}'")
    except Exception:
        pass

    # 1. Пробуем дождаться открытия чата по прямой ссылке
    direct_deadline = time.monotonic() + 10
    while time.monotonic() < direct_deadline:
        _try_click_start_button(page)
        composer = _find_composer(page)
        if composer is not None:
            return composer
        time.sleep(0.5)

    # 2. Фолбэк: поиск бота через строку поиска Telegram Web
    for search_sel in (".input-search input", "input.input-search-input", ".input-search [contenteditable='true']"):
        search_box = page.locator(search_sel).first
        try:
            if search_box.count() > 0 and search_box.is_visible():
                search_box.click()
                search_box.fill(f"@{clean_name}")
                time.sleep(2.0)
                first_chat = page.locator(".search-group-contacts .chatlist-chat, .chatlist-chat").first
                if first_chat.count() > 0 and first_chat.is_visible():
                    first_chat.click()
                    time.sleep(1.5)
                    break
        except Exception:
            continue

    deadline = time.monotonic() + max(timeout_sec - 10, 15)
    while time.monotonic() < deadline:
        _try_click_start_button(page)
        composer = _find_composer(page)
        if composer is not None:
            return composer
        time.sleep(0.5)

    if debug_dir is not None:
        try:
            page.screenshot(path=str(debug_dir / "debug_open_chat.png"))
        except Exception:
            pass

    raise RuntimeError(
        f"Не удалось открыть чат с ботом @{clean_name} и найти поле ввода сообщения (URL: {page.url})."
    )


def _snapshot_incoming_messages(page: Any) -> list[tuple[str, str]]:
    """Возвращает список (message_id, text) для всех входящих сообщений в текущем чате."""
    js = """
    () => {
        const nodes = Array.from(document.querySelectorAll('.bubbles-group .bubble.is-in, .message.is-in'));
        const seen = new Set();
        const out = [];
        for (const el of nodes) {
            const bubble = el.closest('[data-mid]') || el;
            const mid = bubble.getAttribute('data-mid') || '';
            if (mid && seen.has(mid)) continue;
            if (mid) seen.add(mid);
            const msgEl = bubble.querySelector('.message') || bubble;
            const textEl = msgEl.querySelector('.translatable-message') || msgEl;
            const text = (textEl.innerText || textEl.textContent || '').trim();
            out.push([mid, text]);
        }
        return out;
    }
    """
    try:
        rows = page.evaluate(js)
        return [(str(r[0]), str(r[1])) for r in rows]
    except Exception:
        return []


def send_and_wait_reply(
    page: Any,
    composer: Any,
    question: str,
    timeout_sec: int = 120,
    settle_sec: float = 2.5,
) -> tuple[str, str, float]:
    """Отправляет вопрос и ждёт новый стабилизировавшийся ответ бота.

    Возвращает (status, answer_text, elapsed_sec).
    """
    before = _snapshot_incoming_messages(page)
    before_count = len(before)
    last_before_mid = before[-1][0] if before else ""

    composer.click()
    composer.fill("")
    composer.type(question, delay=10)
    page.keyboard.press("Enter")

    t0 = time.monotonic()
    deadline = t0 + timeout_sec

    candidate_mid: str | None = None
    last_text = ""
    last_change_at = time.monotonic()

    while time.monotonic() < deadline:
        current = _snapshot_incoming_messages(page)
        if len(current) > before_count or (
            current and current[-1][0] and current[-1][0] != last_before_mid
        ):
            new_mid, new_text = current[-1]
            if candidate_mid is None:
                candidate_mid = new_mid
                last_text = new_text
                last_change_at = time.monotonic()
            elif new_text != last_text or new_mid != candidate_mid:
                candidate_mid = new_mid
                last_text = new_text
                last_change_at = time.monotonic()
            elif last_text and (time.monotonic() - last_change_at) >= settle_sec:
                return "ok", last_text, round(time.monotonic() - t0, 2)
        time.sleep(0.5)

    if last_text:
        return "ok", last_text, round(time.monotonic() - t0, 2)
    return "timeout", "", round(time.monotonic() - t0, 2)


def write_markdown_report(
    md_path: Path,
    bot_username: str,
    started_at: str,
    records: list[dict[str, Any]],
) -> None:
    """Перезаписывает читаемый Markdown-отчёт с таблицей и полными Q&A."""
    lines = [
        f"# Лог тестирования Telegram-бота {bot_username} через браузер",
        "",
        f"- **Запуск:** {started_at}",
        f"- **Всего вопросов:** {len(records)}",
        f"- **Успешных ответов:** {sum(1 for r in records if r['status'] == 'ok')}",
        "",
        "## Сводка",
        "",
        "| № | Статус | Время (с) | Вопрос |",
        "|---:|:---:|---:|---|",
    ]
    for r in records:
        q_short = r["question"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {r['index']} | {r['status']} | {r['elapsed_sec']} | {q_short} |")

    lines.extend(["", "## Подробные логи (Вопрос — Ответ)", ""])
    for r in records:
        lines.extend(
            [
                f"### Вопрос {r['index']} ({r['status']}, {r['elapsed_sec']} с)",
                f"- **Отправлено:** `{r['timestamp_sent']}`",
                f"- **Получено:** `{r['timestamp_received']}`",
                "",
                "**Вопрос:**",
                f"> {r['question']}",
                "",
                "**Ответ бота:**",
                "",
                r["answer"] if r["answer"] else "_Ответ не получен (таймаут)._",
                "",
                "---",
                "",
            ]
        )

    md_path.write_text("\n".join(lines), encoding="utf-8")


def parse_args() -> argparse.Namespace:
    """Разбор: args."""
    parser = argparse.ArgumentParser(
        description="Тестирование Telegram-бота через Telegram Web в браузере с логированием Q&A."
    )
    parser.add_argument(
        "--bot",
        default=None,
        help="Username бота в Telegram (например, @my_pue_bot). По умолчанию берётся из .env (getMe).",
    )
    parser.add_argument(
        "--questions",
        type=Path,
        default=None,
        help="Путь к .txt или .json файлу со списком вопросов.",
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=ROOT_DIR / "logs" / "bot_web_tests",
        help="Папка для сохранения логов (.jsonl и .md).",
    )
    parser.add_argument(
        "--profile-dir",
        type=Path,
        default=ROOT_DIR / "data" / "tg_web_profile",
        help="Папка профиля браузера для сохранения сессии Telegram Web.",
    )
    parser.add_argument(
        "--browser",
        choices=("chrome", "msedge", "chromium"),
        default="chrome",
        help="Браузер для запуска (по умолчанию chrome).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="Таймаут ожидания ответа на один вопрос в секундах (по умолчанию 300).",
    )
    parser.add_argument(
        "--send-start",
        action="store_true",
        help="Отправить /start перед первым вопросом.",
    )
    parser.add_argument(
        "--generate",
        type=int,
        default=0,
        help="Сгенерировать N вопросов на лету по реальным пунктам ПУЭ через Ollama и сохранить в файл.",
    )
    parser.add_argument(
        "--questions-out",
        type=Path,
        default=None,
        help="Файл для сохранения сгенерированных вопросов (по умолчанию logs/bot_web_tests/questions_<ts>.txt).",
    )
    return parser.parse_args()


def main() -> int:
    """Точка входа CLI."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    args = parse_args()

    bot_username = args.bot or detect_bot_username()
    if not bot_username:
        print(
            "Ошибка: укажите --bot @username_бота или задайте TG_BOT_TOKEN в src/bot/.env",
            file=sys.stderr,
        )
        return 1
    if not bot_username.startswith("@"):
        bot_username = f"@{bot_username}"

    if args.generate > 0:
        if str(ROOT_DIR) not in sys.path:
            sys.path.insert(0, str(ROOT_DIR))
        from scripts.web.generate_pue_questions import generate_questions_from_pue

        gen_out = args.questions_out or (args.log_dir / f"questions_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")
        questions, saved_q_path = generate_questions_from_pue(count=args.generate, out_path=gen_out)
        print(f"Сгенерировано вопросов: {len(questions)} -> {saved_q_path}")
    else:
        questions = load_questions(args.questions)
    if not questions:
        print("Список вопросов пуст.", file=sys.stderr)
        return 1

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(
            "Не установлен playwright. Установите: .\\.venv\\Scripts\\python.exe -m pip install playwright",
            file=sys.stderr,
        )
        return 1

    args.log_dir.mkdir(parents=True, exist_ok=True)
    args.profile_dir.mkdir(parents=True, exist_ok=True)

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    started_at = datetime.now().isoformat(timespec="seconds")
    jsonl_path = args.log_dir / f"run_{run_id}.jsonl"
    md_path = args.log_dir / f"run_{run_id}.md"

    print(f"Бот: {bot_username}")
    print(f"Вопросов: {len(questions)}")
    print(f"Логи: {jsonl_path} и {md_path}")

    records: list[dict[str, Any]] = []

    with sync_playwright() as p:
        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(args.profile_dir),
            "headless": False,
            "viewport": {"width": 1280, "height": 900},
        }
        if args.browser in ("chrome", "msedge"):
            launch_kwargs["channel"] = args.browser

        try:
            context = p.chromium.launch_persistent_context(**launch_kwargs)
        except Exception as exc:
            if args.browser == "chrome":
                print(f"Не удалось запустить Chrome ({exc}), пробую Microsoft Edge...")
                launch_kwargs["channel"] = "msedge"
                context = p.chromium.launch_persistent_context(**launch_kwargs)
            else:
                raise

        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(TG_WEB_K_URL, wait_until="domcontentloaded")
            wait_for_login(page)
            composer = open_bot_chat(page, bot_username, debug_dir=args.log_dir)

            if args.send_start:
                print("\n[0] Отправка /start...")
                send_and_wait_reply(page, composer, "/start", timeout_sec=30, settle_sec=1.5)

            for idx, question in enumerate(questions, start=1):
                ts_sent = datetime.now().isoformat(timespec="seconds")
                print(f"\n[{idx}/{len(questions)}] Вопрос: {question}")
                try:
                    status, answer, elapsed = send_and_wait_reply(
                        page, composer, question, timeout_sec=args.timeout
                    )
                except Exception as exc:
                    status, answer, elapsed = "error", f"Ошибка: {exc}", 0.0
                ts_recv = datetime.now().isoformat(timespec="seconds")

                record = {
                    "index": idx,
                    "bot": bot_username,
                    "timestamp_sent": ts_sent,
                    "timestamp_received": ts_recv,
                    "elapsed_sec": elapsed,
                    "status": status,
                    "question": question,
                    "answer": answer,
                }
                records.append(record)

                with jsonl_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
                write_markdown_report(md_path, bot_username, started_at, records)

                preview = answer.replace("\n", " ")[:140]
                print(f"    Статус: {status} ({elapsed} с) | Ответ: {preview}...")
        finally:
            context.close()

    print(f"\nГотово! Логи сохранены:\n- {jsonl_path}\n- {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
