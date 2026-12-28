"""HTTP 路由；每个文件一件事，新增端点只在这里加一行。"""

from __future__ import annotations

from fastapi import APIRouter

from app.api import (
    account,
    admin,
    assets,
    auth,
    errors,
    generate,
    health,
    images,
    lexicon,
    messages,
    models,
    queues,
    review,
    submissions,
    tasks,
    works,
)

router = APIRouter(prefix="/api")
router.include_router(health.router, tags=["health"])
router.include_router(errors.router, tags=["contract"])
router.include_router(models.router, tags=["models"])
router.include_router(lexicon.router, tags=["lexicon"])
router.include_router(auth.router, tags=["auth"])
router.include_router(account.router, tags=["account"])
router.include_router(admin.router, tags=["admin"])
router.include_router(messages.router, tags=["messages"])
router.include_router(generate.router, tags=["generate"])
router.include_router(tasks.router, tags=["tasks"])
router.include_router(images.router, tags=["images"])
router.include_router(assets.router, tags=["assets"])
router.include_router(submissions.router, tags=["submissions"])
router.include_router(works.router, tags=["works"])
router.include_router(review.router, tags=["admin"])
router.include_router(queues.router, tags=["queue"])
