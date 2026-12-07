"""Генерация ответа V3: Qwen2.5:14b-instruct через Ollama со ссылками на пункты ПУЭ.
LLM участвует только в ответе; поиск выполняет retrieval_v3.hybrid_retriever."""
import time
import requests
from retrieval_v3.hybrid_retriever import ensure

PUE_SYSTEM_PROMPT = ('Ты эксперт-помощник по Правилам устройства электроустановок (ПУЭ). '
                     'Отвечай строго на основе предоставленного контекста. '
                     'Если ответа нет в контексте - явно сообщи об этом. '
                     'Обязательно указывай точные номера пунктов ПУЭ из контекста.')

# Первый фрагмент целиком (п. 1.8.16 — 9738 символов). Остальные короче:
# пять длинных кусков не входят в окно, и Ollama отбрасывает начало подсказки вместе с первым фрагментом.
MAX_FRAGMENT_CHARS = 10000
OTHER_FRAGMENT_CHARS = 2000
NUM_CTX = 8192
NUM_PREDICT = 512


class V3RAGPipeline:
    """Конвейер ответа V3 (RAG): поиск не выполняет — только генерация.

    Берёт релевантные чанки от HybridRetrieverV3, формирует промпт с фрагментами
    ПУЭ и номерами пунктов, вызывает локальную модель через Ollama. Повторные попытки
    при сбоях HTTP; в ответе — текст, список пунктов-источников и метаданные токенов.
    """

    def __init__(self, ollama_url='http://localhost:11434', model_name='qwen2.5:14b-instruct-q4_K_M'):
        """ollama_url — базовый URL API Ollama; model_name — тег модели в Ollama."""
        self.ollama_url, self.model_name = ollama_url, model_name

    def generate_answer(self, query, retrieved_chunks, top_k=5):
        """Собирает контекст из первых top_k чанков и генерирует ответ через Ollama.

        Возвращает dict: answer, sources, status (success | error); при успехе — prompt_tokens, answer_tokens.
        """
        ensure(type(top_k) is int and top_k > 0, 'top_k должен быть положительным целым')
        chunks = retrieved_chunks[:top_k]
        blocks = []
        for i, c in enumerate(chunks, 1):
            limit = MAX_FRAGMENT_CHARS if i == 1 else OTHER_FRAGMENT_CHARS
            clause = c.get('metadata', {}).get('Clause') or 'ПУЭ'
            text = (c.get('content') or '').strip()[:limit]
            blocks.append(f'[{i}] Фрагмент (Пункт {clause}):\n{text}')
        prompt = 'Контекст из ПУЭ:\n' + '\n\n'.join(blocks) + f'\n\nВопрос пользователя: {query}\nОтвет:'
        payload = {'model': self.model_name, 'system': PUE_SYSTEM_PROMPT, 'prompt': prompt, 'stream': False,
                   'keep_alive': '30m',
                   'options': {'temperature': 0.2, 'num_predict': NUM_PREDICT, 'num_ctx': NUM_CTX}}
        last_err: Exception | None = None
        data: dict = {}
        answer = ''
        for attempt in range(3):
            try:
                resp = requests.post(
                    f'{self.ollama_url}/api/generate',
                    json=payload,
                    headers={'Connection': 'close'},
                    timeout=(10, 300),
                )
                resp.raise_for_status()
                data = resp.json()
                answer = data.get('response', '').strip()
                break
            except (requests.RequestException, ValueError) as e:
                last_err = e
                if attempt < 2:
                    time.sleep(3)
        else:
            return {'answer': f'Ошибка генерации: {last_err}', 'sources': [], 'status': 'error'}
        return {'answer': answer, 'sources': [c.get('metadata', {}).get('Clause') for c in chunks],
                'status': 'success', 'prompt_tokens': data.get('prompt_eval_count'),
                'answer_tokens': data.get('eval_count')}

    def ask(self, query, retriever, variant='bm25_e5+rerank', top_k=5):
        """Поиск (HybridRetrieverV3) и ответ со ссылками на пункты ПУЭ."""
        chunks = retriever.search(query, variant=variant, limit=top_k)
        result = self.generate_answer(query, chunks, top_k=top_k)
        result['retrieved'] = [{'rank': c['rank'], 'clause': c['metadata'].get('Clause'), 'chunk_id': c['chunk_id'],
                                'exact_clause': c['exact_clause']} for c in chunks]
        return result