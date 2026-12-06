# Консультант по нормативной документации электроэнергетики

Дипломный проект: Telegram-бот отвечает на вопросы по Правилам устройства электроустановок (ПУЭ) на русском языке. Ответ строится по найденным пунктам документа и содержит ссылки на эти пункты.

Тема: «Разработка интеллектуального Telegram-бота на основе языковой модели для консультирования по нормативной документации в области электроэнергетики (ПУЭ, ПТЭЭП, ГОСТ)». Сейчас в поиске и в боте работает корпус ПУЭ. Формулировка темы и материалы платформы лежат в [`Диплом/`](Диплом/README.md).

## Как устроена текущая система

Рабочий контур бота — **V3**. Вопрос уходит в гибридный поиск по корпусу V2, затем языковая модель собирает ответ.

```
вопрос (Telegram или v3_ask)
        │
        ▼
V3: BM25 + E5 + CLIP → слияние RRF → реранкер BGE
        │     коллекции Milvus: diplom_v2_e5, diplom_v2_clip
        ▼
Ollama, qwen2.5:14b-instruct-q4_K_M
        │
        ▼
ответ со ссылками на пункты ПУЭ
```

Подготовка документов (контур этапов 1–3, код в `src/preprocessing`) идёт отдельно:

```
data/raw (DOCX)
    → data/extracted (Markdown)
    → data/chunked (JSONL)
    → Milvus, коллекция diplom_multimodal
```

| Версия | Где | Что это |
|--------|-----|---------|
| Пайплайн этапов 1–4 | корень, `src/`, `scripts/stage4_eval/` | DOCX → Markdown → чанки → эмбеддинги, поиск и метрики этапа 4 |
| V2 | [`V2/`](V2/README.md) | Корпус, qrels и оценка поиска (Hit, MRR, nDCG). Коллекции, которые читает V3 |
| V3 | [`V3/`](V3/README.md) | Гибридный поиск и генерация ответа. Этот контур вызывает Telegram-бот |
| V4 | [`V4/docs/readme.md`](V4/docs/readme.md) | Замысел пайплайна добавления и обновления документов |
| V5 | [`V5/docs/readme.md`](V5/docs/readme.md) | Замысел сравнения языковых моделей и серверов вывода |

Отчёты по этапам — в [`Этапы/`](Этапы/README.md). Пошаговый запуск с нуля — в [`start/Readme.md`](start/Readme.md).

## Запуск

Команды ниже выполняются из корня репозитория. Полная установка окружения, Milvus, CUDA и загрузка данных — в [`start/Readme.md`](start/Readme.md).

### Telegram-бот

Нужны запущенные Milvus (коллекции `diplom_v2_e5` и `diplom_v2_clip`) и Ollama с моделью `qwen2.5:14b-instruct-q4_K_M`. Токен бота задаётся переменной `TG_BOT_TOKEN` или файлом `.env` в корне либо в `src/bot/` (в git не попадает).

```powershell
$env:TG_BOT_TOKEN = "токен_от_BotFather"
python -m src.bot
```

Тот же сценарий из командной строки, без Telegram:

```powershell
powershell -ExecutionPolicy Bypass -File V3\scripts\run_ask.ps1 -Question "Что сказано в п. 1.7.82?"
```

Первый вопрос загружает E5, CLIP и BGE на GPU и может занять около минуты.

### Поиск по чанкам этапа 3

Если `data/chunked/` уже собран и Milvus запущен (`infra/milvus`):

```powershell
python src\preprocessing\Create_embeddings\load_data.py
python src\preprocessing\Create_embeddings\query.py
```

Параметры читаются из `config/rag_runtime.json`. Коллекция этого контура — `diplom_multimodal`. Её использует оценка этапа 4 (`src/rag/rag_service.py`). Бот к этой коллекции не обращается.

### Оценка

| Задача | Команда | Описание |
|--------|---------|----------|
| Метрики этапа 4 | `scripts\stage4_eval\run_all.ps1` | [`scripts/stage4_eval/README.md`](scripts/stage4_eval/README.md) |
| Шаги поиска V3 | `V3\scripts\run_all.ps1` | [`V3/README.md`](V3/README.md) |

## Структура проекта

```
.
├── src/
│   ├── bot/                     # Telegram-бот: обёртка над V3 (python -m src.bot)
│   ├── rag/                     # Поиск + Ollama для метрик этапа 4
│   └── preprocessing/
│       ├── Create_mds/          # DOCX → Markdown
│       ├── Create_chunkeds/     # Markdown → JSONL-чанки
│       └── Create_embeddings/   # Эмбеддинги, Milvus, query; подпапки E5 и Rerank
├── V2/                          # Корпус, оценка поиска, коллекции e5 / clip / rerank
├── V3/                          # Гибридный поиск и генерация ответа
├── V4/docs/                     # Пайплайн обновления документов (описание)
├── V5/docs/                     # Сравнение моделей и серверов вывода (описание)
├── config/
│   ├── rag_runtime.json         # Milvus, пути, устройства, Ollama
│   └── model_profiles.json      # Профили GPU и каталог моделей
├── data/
│   ├── raw/                     # Исходные DOCX/PDF
│   ├── extracted/               # Markdown
│   ├── chunked/                 # JSONL-чанки пайплайна этапов 1–3
│   ├── rag_eval_questions/      # Вопросы для оценки
│   └── tests24/                 # Билеты электробезопасности
├── scripts/                     # Запуск инфраструктуры, метрики этапа 4, tests24
├── infra/
│   ├── milvus/                  # Docker Compose Milvus
│   └── docker/                  # Ollama, Attu, образ бота
├── start/Readme.md              # Пошаговый запуск
├── Этапы/Reports/               # Отчёты этапов 1–5
├── Диплом/                      # Тема и ТЗ с платформы
├── manual/                      # Методичка по оценке RAG и справочные материалы
├── requirements.txt
└── Readme.md                    # Этот файл
```

Подробнее о скриптах: [`scripts/README.md`](scripts/README.md). О справочнике: [`manual/README.md`](manual/README.md).

## Переключение окружения

Runtime-параметры контура этапов 1–4 лежат в `config/rag_runtime.json`:

- `vector_db.host`, `port`, `collection_name` — Milvus
- `paths.base_data_path`, `paths.chunked_path` — данные
- `models.device_text`, `device_clip`, `text_model_name` — устройства и модель эмбеддингов
- `model_selection.auto_select_text_model` — автовыбор модели по GPU
- `ollama.host`, `ollama.model` — языковая модель (сейчас `qwen2.5:14b-instruct-q4_K_M`)
- `load_data.*`, `query.*`, `query_test.*` — загрузка и тестовый запрос

Профили GPU — в `config/model_profiles.json`. Каталог моделей обновляется так:

```powershell
python scripts\infra_start_system\update_model_profiles.py
```

Поиск и ответ V3 настраиваются в `V3/configs/v3_config.json`, а не в `rag_runtime.json`.

### CUDA для эмбеддингов

Секция `models` в `config/rag_runtime.json`:

| Режим | `device_text` | `device_clip` |
|-------|---------------|---------------|
| CPU | `"cpu"` | `"cpu"` |
| GPU | `"cuda"` | `"cpu"` |

PyTorch с CUDA (после удаления CPU-сборки):

```powershell
pip uninstall torch torchvision -y
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu124
python -c "import torch; print(torch.cuda.is_available())"
```

Для новых видеокарт (RTX 5060 Ti и новее) индекс `cu128`. Если в конфиге указан `"cuda"`, а стоит PyTorch без CUDA, `multimodal_rag.py` переключается на CPU.

Подробнее: [`start/Readme.md`](start/Readme.md), шаг 2.

### Куда смотрит клиент Milvus

Python на хосте, Milvus в Docker на этой же машине:

```json
"vector_db": { "host": "localhost", "port": "19530", "collection_name": "diplom_multimodal" }
```

Скрипт в той же сети Docker Compose, что и Milvus:

```json
"vector_db": { "host": "milvus-standalone", "port": "19530", "collection_name": "diplom_multimodal" }
```

Доступ из WSL2 к Milvus, запущенному в Docker Desktop на Windows:

```json
"vector_db": { "host": "host.docker.internal", "port": "19530", "collection_name": "diplom_multimodal" }
```

Чтобы зафиксировать модель эмбеддингов вручную:

```json
"model_selection": { "auto_select_text_model": false }
```

Тогда берётся `models.text_model_name`. При `auto_select_text_model: true` выбор идёт по `config/model_profiles.json`: имя GPU из `gpu_name_overrides`, иначе профиль по объёму VRAM.

| Профиль | VRAM | Модель эмбеддингов |
|---------|------|--------------------|
| `rtx2060_baseline` | ≤ 8 ГБ | `sentence-transformers/all-MiniLM-L6-v2` |
| `mid_gpu` | 8–12 ГБ | `intfloat/multilingual-e5-base` |
| `high_gpu` | ≥ 12 ГБ | `BAAI/bge-m3` |

## Куда смотреть дальше

| Вопрос | Файл |
|--------|------|
| Установка, Milvus, загрузка, Ollama, бот | [`start/Readme.md`](start/Readme.md) |
| Milvus, Attu, тома | [`infra/milvus/Readme.md`](infra/milvus/Readme.md) |
| Ollama в Docker | [`infra/docker/Dockerfile.ollama/README.md`](infra/docker/Dockerfile.ollama/README.md) |
| Гибридный поиск и оценка V3 | [`V3/README.md`](V3/README.md) |
| Корпус и метрики поиска V2 | [`V2/README.md`](V2/README.md) |
| Отчёты этапов | [`Этапы/README.md`](Этапы/README.md) |
| Метрики этапа 4 | [`scripts/stage4_eval/README.md`](scripts/stage4_eval/README.md) |
