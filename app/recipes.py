from .configs import get_config
from .logger import setup_colored_logger
import httpx, asyncio, backoff, json
# import google.generativeai as genai
from openai import OpenAI
from sentence_transformers import SentenceTransformer
from chromadb.config import Settings
import chromadb
import spacy

logger = setup_colored_logger(__name__)
config = get_config()

nlp = spacy.load("ru_core_news_md")
_model = SentenceTransformer(config.MODEL_NAME)
_chroma_client = chromadb.PersistentClient(
    path=config.CHROMA_PATH,
    settings=Settings(anonymized_telemetry=False)
)
_chroma_collection = _chroma_client.get_or_create_collection(config.COLL_NAME)
logger.debug(f"Размер бд Chroma: {_chroma_collection.count()}")
# _llm_client = OpenAI(api_key=config.API_KEY, base_url=config.BASE_URL)

def make_user_query(product_counts: dict) -> str:
    items = [f"{k} ({v})" for k, v in product_counts.items()]
    return f"У меня есть: {', '.join(items)}"

def preprocess_query(text: str):
    doc = nlp(text.lower())
    tokens = [
        token.lemma_
        for token in doc
        if not token.is_stop and not token.is_punct and len(token.text) > 2
    ]
    return ' '.join(tokens), tokens

def preprocess_for_embed(product_counts: dict) -> str:
    return "; ".join(preprocess_query(name)[0] for name in product_counts.keys())

def coverage(recipe_ingrs: str, inv: list) -> float:
    items = json.loads(recipe_ingrs)
    got, total = 0, len(items)
    for ingr in items:
        # по названию
        name_cleaned = preprocess_query(ingr['name'])[0]
        if name_cleaned in inv:
            got += 1
    return got / total if total else 0

def semantic_search(product_counts: dict, k: int, tot_k: int = 100) -> list[dict]:
    text = preprocess_for_embed(product_counts)
    emb = _model.encode([text], normalize_embeddings=True)[0]
    cand = _chroma_collection.query(
        query_embeddings=[emb.tolist()],
        n_results=tot_k,
        include=['documents', 'metadatas', 'distances']
    )

    logger.debug(f"Найдено {len(cand['metadatas'][0])} кандидатов")

    # По покрытию
    # scored = []
    # inv_cleaned = [preprocess_query(name)[0] for name in product_counts.keys()]
    # for meta, doc in zip(cand['metadatas'][0], cand['documents'][0]):
    #     # logger.debug(f"Проверяем рецепт: {meta['title']}")
    #     cov = coverage(meta['ingredients'], inv_cleaned)
    #     scored.append((cov, meta))
    # scored.sort(key=lambda x: -x[0])

    # По дистанции
    combined = zip(cand['distances'][0], cand['metadatas'][0])
    scored = sorted(combined, key=lambda x: x[0])

    return [meta for _, meta in scored[:k]]


def make_prompt(user_q: str, ctx: list[dict]) -> str:
    parts = [f"Вопрос пользователя:\n{user_q}\n", "База знаний:"]
    for i, meta in enumerate(ctx, start=1):
        parts.append(f"{i}. Название: {meta['title']}")
        parts.append(f"   Рецепт: {meta['recipe']}")
        parts.append(f"   Время: {meta['time']} мин")
        parts.append(f"   Ингредиенты на одну порцию: {meta.get('ingredients_per_one')}")
        parts.append(f"   Аллергены: {meta['allergy']}")
        parts.append(f"   Пищевая ценность: {meta['nutrients']}\n")
    return "\n".join(parts)

@backoff.on_exception(backoff.expo, httpx.HTTPError, max_tries=5)
async def call_llm_async(system_msg: str, user_prompt: str) -> str:
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            f'{config.BASE_URL}/v1/chat/completions',
            json={
                'model': config.LLM_NAME,
                'messages': [
                    {'role': 'system', 'content': system_msg},
                    {'role': 'user', 'content': user_prompt},
                ]
            },
            headers={'Authorization': f'Bearer {config.API_KEY}'}
        )
        resp.raise_for_status()
        return resp.json()['choices'][0]['message']['content']


async def get_recipes(product_counts: dict, k_ctx: int = 10) -> list[str]:
    if not product_counts:
        return ["Продукты не найдены. Добавьте продукты в холодильник."]

    user_q = make_user_query(product_counts)
    logger.info(f"Пользовательский запрос: {user_q}")
    context = semantic_search(product_counts, k_ctx)
    logger.info(f"Контекст для LLM: {context}")

    prompt = make_prompt(user_q, context)
    result = await call_llm_async(config.SYSTEM_MSG, prompt)
    return result.split('\n') if isinstance(result, str) else [result]
