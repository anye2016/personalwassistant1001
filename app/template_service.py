"""模板库：内置周报 / 会议纪要 / 方案 / 复盘四条模板，可本地新增、编辑、删除。

边界：
- 模板只存在本机 SQLite（templates 表），不联网、不写用户目录；
- 内置模板首次初始化时写入一次，之后允许编辑与删除，删掉不会自动重建；
- 模板只负责「预填提示词」，生成文档仍走现有 /api/chat 与 .docx 流程。
"""

from . import logging_service
from .db import now_iso

NAME_MAX = 40
CATEGORY_MAX = 20
SUMMARY_MAX = 120
PROMPT_MAX = 4000
SEED_KEY = "templates_seeded"

BUILTIN_TEMPLATES = [
    {
        "name": "周报",
        "category": "汇报",
        "summary": "本周完成、进行中、风险与需要的支持、下周计划",
        "prompt": (
            "请帮我写一份本周周报，按下面结构输出：\n"
            "1. 本周完成：列 3-5 项，每项一句结论 + 关键结果；\n"
            "2. 进行中：事项、当前进度、预计完成时间；\n"
            "3. 风险与需要的支持：只写真实存在的问题，没有就写「无」；\n"
            "4. 下周计划：3 项以内，按优先级排序。\n"
            "写作要求：先结论后细节，短段落，不写套话。\n"
            "本周实际做了什么："
        ),
    },
    {
        "name": "会议纪要",
        "category": "协作",
        "summary": "会议主题、参会人、结论、待办与待确认事项",
        "prompt": (
            "请把我的会议记录整理成会议纪要，按下面结构输出：\n"
            "1. 会议主题与时间；\n"
            "2. 参会人（不确定就写「待补充」）；\n"
            "3. 讨论要点：每条一句话，只保留有信息量的内容；\n"
            "4. 结论与决定：明确写「已定」还是「待定」；\n"
            "5. 待办：事项 / 负责人 / 截止时间，缺信息的写「待补充」；\n"
            "6. 待确认问题：需要会后跟进的点。\n"
            "不要编造没有提到的负责人和时间。\n"
            "会议原始记录："
        ),
    },
    {
        "name": "方案",
        "category": "决策",
        "summary": "背景与目标、至少两个备选方案、对比与推荐、风险与下一步",
        "prompt": (
            "请帮我写一份方案，按下面结构输出：\n"
            "1. 背景与目标：要解决什么问题、判断成功的标准；\n"
            "2. 备选方案：至少两个，分别写做法、所需投入、优缺点；\n"
            "3. 对比：用要点列表对比关键差异（成本、周期、风险、可逆性）；\n"
            "4. 推荐方案与理由：明确选哪一个，为什么；\n"
            "5. 风险与应对：主要风险 + 应对动作；\n"
            "6. 下一步：3 项以内的具体动作，写清负责人或触发条件。\n"
            "不确定的信息标注「待确认」，不要编造数据。\n"
            "方案背景："
        ),
    },
    {
        "name": "复盘",
        "category": "总结",
        "summary": "目标与结果、做对了什么、没做好什么、根因与改进动作",
        "prompt": (
            "请帮我做一次复盘，按下面结构输出：\n"
            "1. 目标与结果：原定目标、实际结果、差距；\n"
            "2. 做对了什么：可复用的做法，写清为什么有效；\n"
            "3. 没做好什么：只写事实，不做评价；\n"
            "4. 根因分析：从流程、资源、判断三个角度各写一条；\n"
            "5. 改进动作：可落地、有触发时机的动作，3 项以内；\n"
            "6. 下次的判断标准：什么情况下应该换做法。\n"
            "没有数据支撑的地方标注「缺数据」，不要编造。\n"
            "复盘对象与事实："
        ),
    },
]


class TemplateError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code = code
        self.message = message
        self.status = status
        super().__init__(message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


def _clean_name(raw) -> str:
    text = " ".join(str(raw or "").split())
    if not text:
        raise TemplateError("empty_name", "请填写模板名称", 400)
    if len(text) > NAME_MAX:
        raise TemplateError("name_too_long", f"模板名称最多 {NAME_MAX} 个字", 400)
    return text


def _clean_category(raw) -> str:
    text = " ".join(str(raw or "").split()) or "通用"
    if len(text) > CATEGORY_MAX:
        raise TemplateError("category_too_long", f"分类最多 {CATEGORY_MAX} 个字", 400)
    return text


def _clean_summary(raw) -> str:
    text = " ".join(str(raw or "").split())
    if len(text) > SUMMARY_MAX:
        raise TemplateError("summary_too_long", f"说明最多 {SUMMARY_MAX} 个字", 400)
    return text


def _clean_prompt(raw) -> str:
    text = str(raw or "").strip()
    if not text:
        raise TemplateError("empty_prompt", "请填写模板的提示词内容", 400)
    if len(text) > PROMPT_MAX:
        raise TemplateError("prompt_too_long", f"提示词最多 {PROMPT_MAX} 字", 400)
    return text


class TemplateService:
    def __init__(self, store=None, *, logger=None):
        self._store = store
        self._logger = logger

    # ---------- 依赖 ----------

    def store(self):
        if self._store is not None:
            return self._store
        from . import db

        return db

    def query(self, sql: str, params: tuple = ()) -> list:
        return self.store().query(sql, params)

    def execute(self, sql: str, params: tuple = ()) -> int:
        return self.store().execute(sql, params)

    def logger(self):
        return self._logger or logging_service.log_op

    # ---------- 内置种子 ----------

    def ensure_seed(self) -> int:
        """首次使用时写入 4 条内置模板；之后不再重建，删掉就是删掉。"""
        rows = self.query("SELECT value FROM app_meta WHERE key=?", (SEED_KEY,))
        if rows:
            return 0
        now = now_iso()
        inserted = 0
        for index, item in enumerate(BUILTIN_TEMPLATES):
            exists = self.query("SELECT id FROM templates WHERE name=? AND builtin=1", (item["name"],))
            if exists:
                continue
            self.execute(
                "INSERT INTO templates(name, category, summary, prompt, builtin, sort_order, "
                "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    item["name"],
                    item["category"],
                    item["summary"],
                    item["prompt"],
                    1,
                    (index + 1) * 10,
                    now,
                    now,
                ),
            )
            inserted += 1
        self.execute(
            "INSERT OR REPLACE INTO app_meta(key, value) VALUES(?,?)", (SEED_KEY, now)
        )
        return inserted

    # ---------- 读 ----------

    def _row(self, row) -> dict:
        data = dict(row)
        data["builtin"] = bool(data.get("builtin"))
        data["source_label"] = "内置" if data["builtin"] else "本地新增"
        data["prompt_chars"] = len(data.get("prompt") or "")
        return data

    def list(self) -> dict:
        seeded = self.ensure_seed()
        rows = self.query("SELECT * FROM templates ORDER BY sort_order, id")
        items = [self._row(row) for row in rows]
        categories: list[str] = []
        for item in items:
            if item["category"] not in categories:
                categories.append(item["category"])
        return {
            "items": items,
            "counts": {
                "total": len(items),
                "builtin": sum(1 for item in items if item["builtin"]),
                "custom": sum(1 for item in items if not item["builtin"]),
            },
            "categories": categories,
            "seeded": seeded,
            "limits": {"name": NAME_MAX, "category": CATEGORY_MAX, "summary": SUMMARY_MAX, "prompt": PROMPT_MAX},
            "at": now_iso(),
        }

    def get(self, template_id: int) -> dict:
        rows = self.query("SELECT * FROM templates WHERE id=?", (int(template_id),))
        if not rows:
            raise TemplateError("not_found", "模板不存在，可能已被删除", 404)
        return self._row(rows[0])

    # ---------- 写 ----------

    def create(self, name: str, prompt: str, *, category: str = "", summary: str = "") -> dict:
        self.ensure_seed()
        data = {
            "name": _clean_name(name),
            "category": _clean_category(category),
            "summary": _clean_summary(summary),
            "prompt": _clean_prompt(prompt),
        }
        now = now_iso()
        rows = self.query("SELECT MAX(sort_order) AS value FROM templates")
        max_order = int((rows[0]["value"] if rows else 0) or 0)
        template_id = self.execute(
            "INSERT INTO templates(name, category, summary, prompt, builtin, sort_order, "
            "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (data["name"], data["category"], data["summary"], data["prompt"], 0, max_order + 10, now, now),
        )
        self.logger()(
            "template_add",
            summary=f"新增模板：{data['name']}",
            detail={"id": int(template_id), "category": data["category"]},
        )
        return {"template": self.get(template_id), "message": f"已新增模板：{data['name']}"}

    def update(
        self,
        template_id: int,
        *,
        name: str | None = None,
        category: str | None = None,
        summary: str | None = None,
        prompt: str | None = None,
    ) -> dict:
        current = self.get(template_id)
        data = {
            "name": _clean_name(current["name"] if name is None else name),
            "category": _clean_category(current["category"] if category is None else category),
            "summary": _clean_summary(current["summary"] if summary is None else summary),
            "prompt": _clean_prompt(current["prompt"] if prompt is None else prompt),
        }
        self.execute(
            "UPDATE templates SET name=?, category=?, summary=?, prompt=?, updated_at=? WHERE id=?",
            (data["name"], data["category"], data["summary"], data["prompt"], now_iso(), current["id"]),
        )
        self.logger()(
            "template_update",
            summary=f"编辑模板：{data['name']}",
            detail={"id": current["id"], "builtin": current["builtin"]},
        )
        return {"template": self.get(current["id"]), "message": f"已保存模板：{data['name']}"}

    def remove(self, template_id: int) -> dict:
        current = self.get(template_id)
        self.execute("DELETE FROM templates WHERE id=?", (current["id"],))
        self.logger()(
            "template_delete",
            summary=f"删除模板：{current['name']}",
            detail={"id": current["id"], "builtin": current["builtin"]},
        )
        return {
            "deleted": current["id"],
            "builtin": current["builtin"],
            "message": f"已删除模板：{current['name']}",
        }
