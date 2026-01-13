from celery import Celery
from app.configs import get_config
from app.detection import detect_products  # optional, if needed elsewhere
from app.database import SessionLocal  # sync session for Celery worker
from app.models import Product
import io
from PIL import Image
from enum import Enum

config = get_config()
celery_app = Celery(
    'fridge_tasks',
    broker=config.REDIS_URL,
    backend=config.REDIS_URL
)
# Optional: configure task routing or serialization
celery_app.conf.update(
    task_serializer='json',
    result_serializer='json',
    accept_content=['json'],
)

class DetectionMode(str, Enum):
    UPDATE = "update"
    ADD = "add"

@celery_app.task(name=f'detect_and_change')
def detect_and_change(
        user_id: int,
        image_bytes: bytes,
        mode: DetectionMode
) -> dict:
    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    counts = detect_products(image)

    db = SessionLocal()
    try:
        for name, cnt in counts.items():
            record = db.query(Product).filter_by(user_id=user_id, name=name).first()
            if record:
                if mode == DetectionMode.UPDATE:
                    record.count = cnt
                elif mode == DetectionMode.ADD:
                    record.count += cnt
            else:
                db.add(Product(user_id=user_id, name=name, count=cnt))
        db.commit()
    finally:
        db.close()

    return counts
