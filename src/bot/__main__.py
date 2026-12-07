# -*- coding: utf-8 -*-
"""
Telegram-бот по ПУЭ: тонкая обёртка над V3 (тот же сценарий, что v3_ask).
Запуск из корня проекта: python -m src.bot
Токен: переменная окружения TG_BOT_TOKEN (не хранить в репозитории).
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from urllib.parse import urlparse
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(_ROOT / ".env")
    load_dotenv(Path(__file__).with_name(".env"))
except ImportError:
    pass

from src.bot.render_media import extract_media_from_answer
from src.bot.v3_client import VARIANT, TOP_K, ask_pue, preload_ollama, warmup

_LOG_PATH = _ROOT / "logs" / "bot" / "qa.jsonl"
_PID_PATH = _ROOT / "logs" / "bot" / "bot.pid"
_LOG_LOCK = threading.Lock()


def _find_other_bot_pids(my_pid: int) -> list[int]:
    """Ищет PID всех других запущенных процессов python -m src.bot и PID-файла."""
    pids: set[int] = set()
    try:
        if _PID_PATH.exists():
            raw = _PID_PATH.read_text(encoding="utf-8").strip()
            if raw.isdigit():
                pids.add(int(raw))
    except OSError:
        pass

    if sys.platform == "win32":
        try:
            ps_cmd = (
                "Get-CimInstance Win32_Process -Filter \"Name LIKE 'python%'\" | "
                "Where-Object { $_.CommandLine -match '(^|\\s)-m\\s+src\\.bot(\\s|$)' } | "
                "Select-Object -ExpandProperty ProcessId"
            )
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                text=True,
                timeout=8,
                stderr=subprocess.DEVNULL,
            )
            for line in out.splitlines():
                line = line.strip()
                if line.isdigit():
                    pids.add(int(line))
        except Exception:
            pass

    pids.discard(my_pid)
    try:
        pids.discard(os.getppid())
    except Exception:
        pass
    return sorted(pids)


def _kill_stale_bot_processes() -> None:
    """Завершает зависшие или скрытые старые экземпляры бота перед запуском нового."""
    my_pid = os.getpid()
    stale = _find_other_bot_pids(my_pid)
    for pid in stale:
        killed = False
        if sys.platform == "win32":
            try:
                res = subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
                killed = res.returncode == 0
            except Exception:
                pass
        else:
            try:
                os.kill(pid, signal.SIGTERM)
                killed = True
            except OSError:
                pass
        if killed:
            print(f"Завершён старый/зависший процесс бота (PID {pid}).")


def _write_pid_file() -> None:
    try:
        _PID_PATH.parent.mkdir(parents=True, exist_ok=True)
        _PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _cleanup_pid_file() -> None:
    try:
        if _PID_PATH.exists() and _PID_PATH.read_text(encoding="utf-8").strip() == str(os.getpid()):
            _PID_PATH.unlink()
    except OSError:
        pass


START_TEXT = (
    "<b>Бот по Правилам устройства электроустановок (ПУЭ)</b>\n\n"
    "Задайте вопрос своими словами или укажите номер пункта "
    "(например: <i>Что сказано в п. 1.8.16?</i>).\n\n"
    "Поиск идёт в локальной базе V3 (Milvus + BM25 + E5 + CLIP), "
    "ответ формулирует Qwen2.5. Это может занять <b>несколько десятков секунд</b>."
)


def _token() -> str:
    return (os.getenv("TG_BOT_TOKEN") or os.getenv("TOKEN") or "").strip()


def append_qa(record: dict) -> None:
    """Одна строка JSON на вопрос: текст, ответ, пункты, статус, время."""
    row = {"ts": datetime.now().astimezone().isoformat(timespec="seconds"), **record}
    line = json.dumps(row, ensure_ascii=False) + "\n"
    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _LOG_LOCK:
            with _LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(line)
    except OSError as e:
        print(f"Не удалось записать лог вопросов: {e}")


_LATEX_REPLACEMENTS = (
    (r"\\leq?", "≤"),
    (r"\\geq?", "≥"),
    (r"\\neq?", "≠"),
    (r"\\approx", "≈"),
    (r"\\pm", "±"),
    (r"\\times", "×"),
    (r"\\cdot", "·"),
    (r"\\Omega", "Ом"),
    (r"\\mu", "мк"),
    (r"\\circ", "°"),
    (r"\\infty", "∞"),
    (r"\\to|\\rightarrow", "→"),
)
_SUPERSCRIPTS = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")
_SUBSCRIPTS = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")


def clean_formula_text(text: str) -> str:
    """Преобразует LaTeX-формулы ($TN$, $U_0$, \\le и т.п.) в читаемый текст/Unicode для Telegram."""
    def _replace_math(inner: str) -> str:
        s = inner.strip()
        s = re.sub(r"\\(?:text|mathrm|mathbf|mathit|operatorname)\{([^{}]*)\}", r"\1", s)
        s = re.sub(r"\\frac\{([^{}]*)\}\{([^{}]*)\}", r"\1 / \2", s)
        for pattern, repl in _LATEX_REPLACEMENTS:
            s = re.sub(pattern + r"(?![a-zA-Z])", repl, s)
        s = re.sub(r"\^\{([0-9+-]+)\}", lambda m: m.group(1).translate(_SUPERSCRIPTS), s)
        s = re.sub(r"\^([0-9])", lambda m: m.group(1).translate(_SUPERSCRIPTS), s)
        s = re.sub(r"_\{([0-9]+)\}", lambda m: m.group(1).translate(_SUBSCRIPTS), s)
        s = re.sub(r"_([0-9])", lambda m: m.group(1).translate(_SUBSCRIPTS), s)
        s = re.sub(r"_\{([^{}]+)\}", r"\1", s)
        s = s.replace("{", "").replace("}", "")
        s = re.sub(r"\\([%&_#])", r"\1", s)
        return s.strip()

    text = re.sub(r"\$\$(.+?)\$\$", lambda m: _replace_math(m.group(1)), text, flags=re.DOTALL)
    text = re.sub(r"\\\[(.+?)\\\]", lambda m: _replace_math(m.group(1)), text, flags=re.DOTALL)
    text = re.sub(r"\\\((.+?)\\\)", lambda m: _replace_math(m.group(1)), text, flags=re.DOTALL)
    text = re.sub(r"(?<!\\)\$([^\$\n]+?)\$", lambda m: _replace_math(m.group(1)), text)
    return text


def _format_body_html(raw_text: str) -> str:
    cleaned = clean_formula_text(raw_text)
    escaped = html.escape(cleaned)
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)


def format_answer(result: dict, elapsed_s: float | None = None) -> str:
    """HTML для Telegram: ответ, пункты ПУЭ, пометка exact clause, время."""
    raw_answer = (result.get("answer") or "").strip() or "Пустой ответ модели."
    answer = _format_body_html(raw_answer)
    sources = []
    for item in result.get("sources") or []:
        if item and item not in sources:
            sources.append(str(item))
    src_html = ", ".join(f"<code>{html.escape(s)}</code>" for s in sources)
    retrieved = result.get("retrieved") or []
    exact = next((r for r in retrieved if r.get("exact_clause") and r.get("clause")), None)

    if result.get("status") == "error":
        text = f"Не удалось сформировать ответ.\n{answer}"
    else:
        text = answer
        if src_html:
            text += f"\n\n<b>Пункты ПУЭ:</b> {src_html}"
        if exact:
            text += (
                f"\n<i>Пункт из вопроса поставлен первым: "
                f"{html.escape(str(exact['clause']))}</i>"
            )
    if elapsed_s is not None:
        text += f"\n<i>Время ответа: {elapsed_s:.2f} с</i>"

    if len(text) > 4000:
        text = text[:3990] + "…"
    return text


async def _typing(message, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await message.bot.send_chat_action(message.chat.id, "typing")
        except Exception:
            return
        try:
            await asyncio.wait_for(stop.wait(), timeout=4)
        except asyncio.TimeoutError:
            continue


def _check_servers() -> None:
    """Быстрая проверка доступности Milvus и Ollama перед загрузкой моделей."""
    milvus_uri = os.getenv("MILVUS_URI") or "http://localhost:19530"
    if "://" not in milvus_uri:
        milvus_uri = f"http://{milvus_uri}"
    parsed_m = urlparse(milvus_uri)
    m_host = os.getenv("MILVUS_HOST") or parsed_m.hostname or "localhost"
    m_port = int(os.getenv("MILVUS_PORT") or parsed_m.port or 19530)

    ollama_url = (os.getenv("OLLAMA_HOST") or "http://localhost:11434").strip().rstrip("/")
    if "://" not in ollama_url:
        ollama_url = f"http://{ollama_url}"

    missing: list[str] = []
    try:
        with socket.create_connection((m_host, m_port), timeout=2):
            pass
    except OSError:
        missing.append(f"Milvus ({m_host}:{m_port})")

    try:
        with urllib.request.urlopen(f"{ollama_url}/api/tags", timeout=2) as resp:
            if resp.status != 200:
                missing.append(f"Ollama ({ollama_url})")
    except Exception:
        missing.append(f"Ollama ({ollama_url})")

    if missing:
        print("\n[!] Серверы не найдены — надо что-то делать! )))")
        print("Недоступны:", ", ".join(missing))
        print("Запустите Docker Desktop и контейнеры Milvus и Ollama, затем повторите запуск бота.\n")
        sys.exit(1)


async def main() -> None:
    """Инициализация бота, прогрев V3/Ollama, long polling aiogram."""
    _kill_stale_bot_processes()
    _write_pid_file()
    _check_servers()

    token = _token()
    if not token:
        print("TG_BOT_TOKEN не задан. Укажите переменную окружения (токен от BotFather).")
        sys.exit(1)

    try:
        from aiogram import Bot, Dispatcher
        from aiogram.enums import ParseMode
        from aiogram.filters import CommandStart
        from aiogram.types import BufferedInputFile, Message
    except ImportError:
        print("aiogram не установлен. Выполните: pip install aiogram>=3.0")
        sys.exit(1)

    try:
        from aiogram.client.default import DefaultBotProperties
        bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    except Exception:
        bot = Bot(token=token, parse_mode=ParseMode.HTML)

    print(f"Лог вопросов и ответов: {_LOG_PATH}")
    print(f"Загрузка V3 (вариант {VARIANT}, top_k={TOP_K})...")
    try:
        warmup()
    except Exception as e:
        print(f"Не удалось инициализировать V3: {e}")
        print("Проверьте Milvus, корпус V2 и V3/configs/v3_config.json.")
        sys.exit(1)

    print("Прогрев модели Ollama...")
    try:
        sec = preload_ollama()
        print(f"Модель Ollama загружена заранее ({sec:.2f} с).")
    except Exception as e:
        print(f"Предупреждение: не удалось заранее прогреть Ollama ({e}).")

    dp = Dispatcher()

    @dp.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        """Cmd start."""
        await message.answer(START_TEXT)

    @dp.message()
    async def handle_query(message: Message) -> None:
        """Handle query."""
        question = (message.text or "").strip()
        if not question:
            await message.answer("Пришлите текстовый вопрос по ПУЭ.")
            return

        stop = asyncio.Event()
        typer = asyncio.create_task(_typing(message, stop))
        started = time.perf_counter()
        record = {
            "chat_id": message.chat.id,
            "user_id": message.from_user.id if message.from_user else None,
            "question": question,
            "variant": VARIANT,
            "top_k": TOP_K,
        }
        try:
            from retrieval_v3.hybrid_retriever import V3Error
            try:
                result = await asyncio.to_thread(ask_pue, question)
            except V3Error as e:
                record["status"] = "error"
                record["answer"] = ""
                record["error"] = str(e)
                await message.answer(f"Ошибка поиска V3: {html.escape(str(e))}")
                return
            raw_answer = (result.get("answer") or "").strip()
            prepared_answer, media_items = extract_media_from_answer(raw_answer)
            record["status"] = result.get("status") or "success"
            record["answer"] = clean_formula_text(prepared_answer)
            record["media_count"] = len(media_items)
            record["sources"] = [str(s) for s in (result.get("sources") or []) if s]
            record["retrieved"] = result.get("retrieved") or []
            elapsed_s = round(time.perf_counter() - started, 3)
            await message.answer(
                format_answer({**result, "answer": prepared_answer}, elapsed_s=elapsed_s)
            )
            for idx, (caption, png_bytes) in enumerate(media_items, start=1):
                await message.answer_photo(
                    BufferedInputFile(png_bytes, filename=f"pue_media_{idx}.png"),
                    caption=caption,
                )
        except Exception as e:
            record["status"] = "error"
            record.setdefault("answer", "")
            record["error"] = str(e)
            elapsed_s = round(time.perf_counter() - started, 3)
            await message.answer(
                f"Не удалось обработать вопрос. Проверьте, что запущены Milvus и Ollama.\n"
                f"<i>Время ответа: {elapsed_s:.2f} с</i>"
            )
            print(f"Ошибка обработки: {e}")
        finally:
            record["elapsed_s"] = round(time.perf_counter() - started, 3)
            append_qa(record)
            ts_short = datetime.now().strftime("%H:%M:%S")
            q_short = question.replace("\n", " ")[:70]
            a_short = (record.get("answer") or "").replace("\n", " ")[:90]
            print(f"[{ts_short}] {record['elapsed_s']:.2f} с | {record.get('status')} | Q: {q_short} | A: {a_short}")
            stop.set()
            typer.cancel()
            try:
                await typer
            except asyncio.CancelledError:
                pass

    class _IgnoreSingleReconnectFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            """Filter."""
            msg = record.getMessage()
            return not ("ServerDisconnectedError" in msg and "tryings = 0" in msg)

    logging.getLogger("aiogram.dispatcher").addFilter(_IgnoreSingleReconnectFilter())

    print("Бот запущен, ожидание сообщений. Остановка: Ctrl+C")
    network_error = False
    try:
        await dp.start_polling(bot, polling_timeout=20)
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    except Exception as e:
        text = str(e)
        if type(e).__name__ == "TelegramNetworkError" or "api.telegram.org" in text:
            network_error = True
        else:
            raise
    finally:
        _cleanup_pid_file()
        try:
            await bot.session.close()
        except Exception:
            pass
        _show_stopped()
    if network_error:
        print(
            "Нет связи с api.telegram.org:443. "
            "Без VPN Telegram Bot API отсюда недоступен, бот не может получать сообщения."
        )
        sys.exit(1)


_stop_shown = False


def _show_stopped() -> None:
    global _stop_shown
    if not _stop_shown:
        print("Бот остановлен.")
        _stop_shown = True


def _loop_exception_handler(loop, context) -> None:
    exc = context.get("exception")
    msg = str(context.get("message") or "")
    if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)):
        return
    if "Event loop is closed" in str(exc or "") or "Event loop is closed" in msg:
        return
    loop.default_exception_handler(context)


def run() -> None:
    """Синхронная обёртка: event loop, SIGINT на Windows, вызов main()."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    def _sigint(_signum=None, _frame=None):
        _show_stopped()
        os._exit(130)

    signal.signal(signal.SIGINT, _sigint)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _sigint)

    loop = None
    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.set_exception_handler(_loop_exception_handler)
        loop.run_until_complete(main())
    except KeyboardInterrupt:
        _show_stopped()
        os._exit(130)
    except SystemExit:
        raise
    finally:
        if loop is not None:
            try:
                loop.close()
            except Exception:
                pass


if __name__ == "__main__":
    run()
