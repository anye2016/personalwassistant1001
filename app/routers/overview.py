"""首页聚合接口：一次返回新建待办所需的四块数据，避免前端串四个请求。"""

from fastapi import APIRouter

from ..intel_service import IntelService
from ..todo_service import TodoError, TodoService

router = APIRouter(prefix="/api", tags=["overview"])

HOME_LIMIT = 5


def _todo_brief(item: dict) -> dict:
    return {
        "id": item["id"],
        "name": item["name"],
        "created_date": item["created_date"],
        "done_at": item.get("done_at"),
        "doc_count": int(item.get("doc_count") or 0),
        "has_doc": bool(int(item.get("doc_count") or 0)),
        "disk_state": item.get("disk_state", ""),
        "dir_path": item.get("dir_path", ""),
    }


@router.get("/overview")
def overview(check: int = 0) -> dict:
    """首页四块数据：进行中待办、已办结、今日情报、工作目录状态。"""
    todos = {"active": [], "done": [], "active_total": 0, "done_total": 0, "error": ""}
    reminders = {"today": [], "overdue": [], "counts": {"today": 0, "overdue": 0}}
    try:
        listing = TodoService().list(None, check=bool(check))
        items = listing.get("items", [])
        active = [item for item in items if item["status"] == "active"]
        done = sorted(
            (item for item in items if item["status"] == "done"),
            key=lambda item: item.get("done_at") or "",
            reverse=True,
        )
        todos.update(
            {
                "active": [_todo_brief(item) for item in active[:HOME_LIMIT]],
                "done": [_todo_brief(item) for item in done[:HOME_LIMIT]],
                "active_total": len(active),
                "done_total": len(done),
            }
        )
        reminders = listing.get("reminders") or reminders
    except TodoError as exc:
        todos["error"] = exc.message

    intel = IntelService().today()
    intel_items = [
        {
            "id": item["id"],
            "title": item["title"],
            "points": item["points"],
            "advice": item["advice"],
            "source_name": item["source_name"],
            "source_tier": item["source_tier"],
            "tier_label": item["tier_label"],
            "topic": item["topic"],
            "topic_label": item["topic_label"],
            "links": item.get("links") or [],
        }
        for item in (intel.get("items") or [])[:HOME_LIMIT]
    ]

    return {
        "todos": todos,
        "reminders": reminders,
        "intel": {
            "available": bool(intel_items),
            "generated": bool(intel.get("generated")),
            "date": intel.get("date"),
            "notice": intel.get("notice", ""),
            "items": intel_items,
            "fetch_time": intel.get("fetch_time", "08:20"),
            "scheduled_time": intel.get("scheduled_time", "08:30"),
            "sources_ready": (intel.get("sources") or {}).get("ready", 0),
            "sources_total": (intel.get("sources") or {}).get("total", 0),
            "network_enabled": bool(intel.get("network_enabled")),
            "model_label": (intel.get("model") or {}).get("label", ""),
        },
    }
