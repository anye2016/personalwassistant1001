"""全局搜索接口：只查本地索引，不联网。"""

from fastapi import APIRouter

from .. import search_selftest
from ..search_service import SearchService

router = APIRouter(prefix="/api/search", tags=["search"])


@router.get("")
def search(q: str = "", limit: int = 10) -> dict:
    return SearchService().search(q, limit=limit)


@router.post("/selftest")
def run_selftest() -> dict:
    return search_selftest.run_selftest()
