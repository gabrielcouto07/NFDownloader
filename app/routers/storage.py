"""Routes for storage auditing and cleanup."""

from __future__ import annotations

from fastapi import APIRouter

from app.services.storage_service import storage_manager

router = APIRouter()


@router.get("/audit")
async def audit_storage() -> dict:
    """Inspect the current NFSE disk structure."""
    return storage_manager.audit_structure()


@router.post("/rebuild")
async def rebuild_storage() -> dict:
    """Rebuild the NFSE disk structure by moving misplaced files."""
    return storage_manager.rebuild_clean_structure()
