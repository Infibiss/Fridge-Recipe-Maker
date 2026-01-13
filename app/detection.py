import torch
from transformers import AutoProcessor, AutoModelForZeroShotObjectDetection
from PIL import Image
from collections import Counter

from ultralytics import settings

from .configs import get_config
import httpx, asyncio, backoff, json

config = get_config()
device = config.DEVICE

# Загрузка OWL-ViT модели для zero-shot детекции
processor = AutoProcessor.from_pretrained(config.MODEL_ID)
owl_model = AutoModelForZeroShotObjectDetection.from_pretrained(config.MODEL_ID).to(device)

PRODUCT_LABELS = []
def get_prod_labels() -> list[str]:
    if not PRODUCT_LABELS:
        for label in config.PRODUCT_LABELS_ENG2RUS.keys():
            PRODUCT_LABELS.append(label)
    return PRODUCT_LABELS

@backoff.on_exception(backoff.expo, RuntimeError, max_tries=3)
def detect_products(image: Image.Image, threshold: float = config.DETECTION_THRESHOLD) -> dict:
    # Подготовка текстов для детекции
    texts = get_prod_labels()

    # Предобработка
    inputs = processor(text=texts, images=image, return_tensors="pt").to(device)

    # Предсказание
    with torch.no_grad():
        outputs = owl_model(**inputs)

    # Постобработка
    results = processor.post_process_grounded_object_detection(
        outputs, threshold=threshold, target_sizes=[image.size]
    )[0]

    # Подсчет количества каждого продукта
    detected_labels = [config.PRODUCT_LABELS_ENG2RUS.get(texts[i], 'Не распознано') for i in results["labels"]]
    counts = Counter(detected_labels)

    return dict(counts)

