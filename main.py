from fastapi import FastAPI, Depends, UploadFile, File, HTTPException, Query
from enum import Enum
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app import models, schemas, detection, recipes
from app.database import get_async_db, async_engine, Base
from app.celery_app import celery_app, detect_and_change, DetectionMode
from starlette.concurrency import run_in_threadpool
from contextlib import asynccontextmanager
from passlib.context import CryptContext

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Создаем таблицы асинхронно
    async with async_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield

app = FastAPI(
    lifespan=lifespan,
    title="Fridge Assistant API",
    # version="1.0.0",
)

@app.get('/users/login/', response_model=schemas.User)
async def login_endpoint(
        user: schemas.UserLogin,
        db: AsyncSession = Depends(get_async_db)
):
    db_user = await db.execute(select(models.User).filter_by(email=user.email))
    db_user = db_user.scalar_one_or_none()

    if not db_user or not pwd_context.verify(user.password, db_user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    return db_user

@app.post('/users/signup', response_model=schemas.User)
async def signup_endpoint(
        user: schemas.UserCreate,
        db: AsyncSession = Depends(get_async_db)
):
    result = await db.execute(select(models.User).filter(models.User.email == user.email))
    db_user = result.scalars().first()
    if db_user:
        raise HTTPException(status_code=400, detail="User already exists")

    hashed_password = pwd_context.hash(user.password)
    db_user = models.User(
        name=user.name,
        email=user.email,
        password_hash=hashed_password
    )
    db.add(db_user)
    await db.commit()
    await db.refresh(db_user)
    return db_user

@app.get('/users/{user_id}/info', response_model=schemas.User)
async def get_user_endpoint(
        user_id: int,
        db: AsyncSession = Depends(get_async_db)
):
    user = await db.get(models.User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user

@app.post('/users/{user_id}/detect', response_model=schemas.TaskBase)
async def detect_products_endpoint(
        user_id: int,
        mode: DetectionMode = Query(DetectionMode.UPDATE, description="Режим детекции: обновить или добавить"),
        file: UploadFile = File(...),
        db: AsyncSession = Depends(get_async_db)
):
    user = await db.get(models.User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    img_bytes = await file.read()
    task = detect_and_change.delay(user_id, img_bytes, mode)
    return schemas.TaskBase(task_id=task.id)

@app.get('/tasks/{task_id}', response_model=schemas.TaskResponse)
async def get_task_status_endpoint(
        task_id: str
):
    result = celery_app.AsyncResult(task_id)
    if not result:
        raise HTTPException(status_code=404, detail="Task not found")
    return schemas.TaskResponse(
        task_id=task_id,
        status=result.status,
        counts=result.result if result.successful() else None
    )

@app.get('/users/{user_id}/recipes', response_model=schemas.RecipeResponse)
async def get_recipes_endpoint(
        user_id: int,
        db: AsyncSession = Depends(get_async_db)
):
    user = await db.get(models.User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    product_counts = {p.name: p.count for p in user.products}
    r = await recipes.get_recipes(product_counts)
    return schemas.RecipeResponse(recipes=r)

class ChangeMode(str, Enum):
    ADD = "add"
    REMOVE = "remove"
    DELETE = "delete"

@app.post('/users/{user_id}/change_products', response_model=schemas.User)
async def change_products_endpoint(
        user_id: int,
        product: schemas.ProductCountBase,
        mode: ChangeMode = Query(ChangeMode.ADD, description="Действие: добавить, убрать или удалить"),
        db: AsyncSession = Depends(get_async_db)
):
    user = await db.get(models.User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    result = await db.execute(select(models.Product).filter_by(user_id=user_id, name=product.name))
    record = result.scalar_one_or_none()

    if mode == ChangeMode.ADD:
        if record:
            record.count += product.count
        else:
            new_product = models.Product(user_id=user_id, name=product.name, count=product.count)
            db.add(new_product)
    elif mode == ChangeMode.REMOVE:
        if not record:
            raise HTTPException(status_code=404, detail="Product not found")

        record.count -= product.count
        if record.count <= 0:
            await db.delete(record)
    elif mode == ChangeMode.DELETE:
        if not record:
            raise HTTPException(status_code=404, detail="Product not found")

        await db.delete(record)

    await db.commit()
    await db.refresh(user)
    return user



