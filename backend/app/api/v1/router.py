from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import assets, auth, budget, credentials, ledger, series, shots

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(credentials.router)
api_router.include_router(budget.router)
api_router.include_router(assets.router)
api_router.include_router(series.router)
api_router.include_router(shots.router)
api_router.include_router(ledger.router)
