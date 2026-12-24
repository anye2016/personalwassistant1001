"""画像与写作风格（M4）：两阶段蒸馏、双版本链、差异确认后写入。

关键约束（需求说明 v0.4 F-1 ~ F-4 / R12 / R17）：
- `kind=profile` 与 `kind=style` 是两条独立版本链，回滚互不影响；
- 任何变更都追加新版本，不原地修改；回滚也是"新增一个指向旧内容的版本"；
- 生成 / 重生成 / 回滚都先返回差异预览，用户确认后才写库，不存在静默变化；
- 模型通道不可用时，生成入口禁用并说明原因；编辑、版本、回滚、差异查看不依赖模型；
- 首次访问写入一份明确标注的内置示例初版，保证页面不空、可编辑可验证。
"""

import difflib
import re
import sqlite3
import threading
from collections import Counter
from pathlib import Path

from . import db

KINDS = {"profile": "个人工作画像", "style": "写作风格"}
SOURCE_LABELS = {
    "seed": "内置示例",
    "manual": "手动编辑",
    "rule": "规则提取",
    "model": "模型生成",
    "rollback": "回滚",
}
MAX_CHARS = 20000
MAX_DIFF_LINES = 400

PROFILE_SCHEMA = """
CREATE TABLE IF NOT EXISTS profile_versions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,
    version    INTEGER NOT NULL,
    content    TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT 'manual',
    summary    TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(kind, version)
);
CREATE INDEX IF NOT EXISTS idx_profile_kind ON profile_versions(kind, version DESC);
"""

SEED_CONTENT = {
    "profile": """# 个人工作画像（内置示例初版）

> 这是示例内容，可直接编辑，或点「从已扫描文档提取」用你自己的工作资料生成。

## 关注领域
- 供应商评估与合作推进
- 年度预算与成本控制
- 内部流程与制度落地

## 工作方式
- 先收集材料，再列可选方案，最后给结论
- 重要事项留书面记录（会议纪要、报告、复盘）

## 判断偏好
- 优先考虑可执行性与风险，其次才是速度
- 对数字、责任人和时间节点要求明确""",
    "style": """# 写作风格（内置示例初版）

> 这是示例内容，可直接编辑，或点「从已扫描文档提取」按你的文档格式统计生成。

## 语气
- 克制、直接，先结论后依据
- 不堆形容词和口号，少用“非常、极大、全面”一类词

## 结构
- 开头一句话说明目的和结论
- 正文用短段落加编号要点，一段只说一件事
- 结尾给出下一步动作与时间点

## 用词
- 多用具体名词、数字和动作动词
- 中英混排时中文为主，术语保留英文原词""",
}


class ProfileError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, *, details=None, consent=None):
        self.code = code
        self.message = message
        self.status = status
        self.details = details or []
        self.consent = consent
        super().__init__(message)

    def to_dict(self) -> dict:
        data = {"code": self.code, "message": self.message, "details": self.details}
        if self.consent is not None:
            data["consent"] = self.consent
        return data


def normalize(content: str) -> str:
    text = (content or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def _now() -> str:
    return db.now_iso()


def diff_lines(old: str, new: str) -> dict:
    """逐行差异；新增/删除/相同行都带行号，前端按行渲染。"""
    a = (old or "").splitlines()
    b = (new or "").splitlines()
    matcher = difflib.SequenceMatcher(None, a, b)
    rows: list[dict] = []
    added = removed = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                rows.append({"op": "same", "text": a[i1 + offset], "old_no": i1 + offset + 1, "new_no": j1 + offset + 1})
        elif tag == "delete":
            for index in range(i1, i2):
                rows.append({"op": "del", "text": a[index], "old_no": index + 1, "new_no": None})
                removed += 1
        elif tag == "insert":
            for index in range(j1, j2):
                rows.append({"op": "add", "text": b[index], "old_no": None, "new_no": index + 1})
                added += 1
        else:  # replace
            for index in range(i1, i2):
                rows.append({"op": "del", "text": a[index], "old_no": index + 1, "new_no": None})
                removed += 1
            for index in range(j1, j2):
                rows.append({"op": "add", "text": b[index], "old_no": None, "new_no": index + 1})
                added += 1
    truncated = len(rows) > MAX_DIFF_LINES
    return {
        "lines": rows[:MAX_DIFF_LINES],
        "added": added,
        "removed": removed,
        "truncated": truncated,
        "changed": added > 0 or removed > 0,
    }


def _validate_kind(kind: str) -> str:
    if kind not in KINDS:
        raise ProfileError("bad_kind", "未知的版本链类型（只支持 profile / style）")
    return kind


def _clean_content(content: str) -> str:
    if not isinstance(content, str):
        raise ProfileError("bad_content", "内容需为文本")
    text = normalize(content)
    if not text.strip():
        raise ProfileError("empty_content", "画像 / 风格内容不能为空")
    if len(text) > MAX_CHARS:
        raise ProfileError("too_long", f"内容过长（最多 {MAX_CHARS} 字符）")
    return text


# ---------- 存储 ----------


class DbStore:
    """应用内使用：复用全局 SQLite 连接。"""

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(row) for row in db.query(sql, params)]

    def execute(self, sql: str, params: tuple = ()) -> int:
        return db.execute(sql, params)

    def close(self) -> None:
        return None


class SqliteStore:
    """自检使用：独立临时库，不影响用户数据。"""

    def __init__(self, path):
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(PROFILE_SCHEMA)
        self._conn.commit()

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def execute(self, sql: str, params: tuple = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur.lastrowid

    def close(self) -> None:
        with self._lock:
            self._conn.close()


# ---------- 扫描上下文与规则提取 ----------


def _default_scan_provider(settings: dict) -> dict | None:
    """从 M3 的扫描结果里取类别统计与少量正文，用于规则提取与模型蒸馏。"""
    from . import scan_service

    work_dir = (settings.get("work_dir") or "").strip()
    if not work_dir:
        return None
    try:
        canonical = str(Path(work_dir).expanduser().resolve())
    except OSError:
        return None
    job = scan_service.job_for_dir(canonical)
    if not job:
        return None
    rows = db.query(
        "SELECT rel_path, category, method FROM scan_files WHERE job_id=? AND status='done' "
        "ORDER BY category, rel_path",
        (job["id"],),
    )
    if not rows:
        return None
    counts = Counter(row["category"] for row in rows)
    base = Path(job["work_dir"])
    chosen: list[dict] = []
    seen_categories: Counter = Counter()
    for row in rows:
        category = row["category"] or "其他"
        if seen_categories[category] >= 2:
            continue
        seen_categories[category] += 1
        text = ""
        try:
            text = scan_service.extract_docx_text(base / row["rel_path"], max_chars=2000)
        except Exception:  # noqa: BLE001 - 读不到正文不影响统计
            text = ""
        chosen.append({"rel_path": row["rel_path"], "category": category, "text": text})
        if len(chosen) >= 6:
            break
    return {
        "job_id": job["id"],
        "work_dir": job["work_dir"],
        "total_docx": len(rows),
        "counts": dict(counts),
        "docs": chosen,
    }


def _share(count: int, total: int) -> str:
    if not total:
        return "0%"
    return f"{round(count / total * 100)}%"


def build_rule_profile(ctx: dict) -> str:
    counts = ctx.get("counts") or {}
    total = int(ctx.get("total_docx") or 0)
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    lines = [
        "# 个人工作画像（规则提取）",
        "",
        f"> 依据最近一次扫描：共 {total} 份 .docx，覆盖 {len(ordered)} 个类别。"
        "本节由文件类别与命名规则统计得出，未调用模型，可直接编辑。",
        "",
        "## 关注领域",
    ]
    for name, count in ordered[:5]:
        lines.append(f"- {name}：{count} 份（{_share(count, total)}）")
    if not ordered:
        lines.append("- 暂无归类结果")

    names = [doc.get("rel_path", "") for doc in ctx.get("docs") or []]
    dated = sum(1 for name in names if re.search(r"\d{4}[-年]\d{1,2}|\d{6,8}", name))
    versioned = sum(1 for name in names if re.search(r"v\d|第[一二三四五六七八九十\d]+版|修订", name, re.I))
    lines += ["", "## 文档命名习惯"]
    if names:
        lines.append(f"- 抽样 {len(names)} 个文件名，含日期 {dated} 个、含版本号 {versioned} 个")
    else:
        lines.append("- 暂无可抽样文件名")
    if named_ratio := (dated / len(names) if names else 0):
        lines.append("- 习惯用日期标记文档，便于按时间回溯" if named_ratio >= 0.4 else "- 日期标记使用较少，可考虑在重要文档名中补日期")

    top = ordered[0][0] if ordered else ""
    if top:
        lines += [
            "",
            "## 工作方式（推断）",
            f"- 以「{top}」类文档为主，日常大概率围绕该类事项推进",
            "- 建议把结论、责任人和时间点写进文档首段，方便后续回看",
        ]
    return "\n".join(lines)


def _text_stats(ctx: dict) -> dict:
    docs = [doc for doc in (ctx.get("docs") or []) if doc.get("text")]
    paragraphs: list[str] = []
    for doc in docs:
        for line in doc["text"].splitlines():
            line = line.strip()
            if line:
                paragraphs.append(line)
    if not paragraphs:
        return {"docs": len(docs), "paragraphs": 0}
    lengths = [len(p) for p in paragraphs]
    numbered = sum(1 for p in paragraphs if re.match(r"^(\d+[.、)]|[一二三四五六七八九十]+、|[-•·*])\s*", p))
    headings = sum(1 for p in paragraphs if re.match(r"^(#{1,4}\s|[一二三四五六七八九十]+、|第[一二三四五六七八九十\d]+[章节])", p))
    cjk = sum(1 for ch in "".join(paragraphs) if "\u4e00" <= ch <= "\u9fff")
    total_chars = sum(lengths) or 1
    return {
        "docs": len(docs),
        "paragraphs": len(paragraphs),
        "avg_len": round(sum(lengths) / len(lengths), 1),
        "short_ratio": round(sum(1 for n in lengths if n <= 40) / len(lengths), 2),
        "numbered_ratio": round(numbered / len(paragraphs), 2),
        "heading_ratio": round(headings / len(paragraphs), 2),
        "cjk_ratio": round(cjk / total_chars, 2),
    }


def build_rule_style(ctx: dict) -> str:
    stats = _text_stats(ctx)
    lines = [
        "# 写作风格（规则提取）",
        "",
    ]
    if not stats.get("paragraphs"):
        lines += [
            "> 最近一次扫描的文档正文未能读取，以下为通用建议，可直接编辑。",
            "",
            "## 语气",
            "- 直接、克制，先给结论",
            "",
            "## 结构",
            "- 开头一句话说明目的，正文用短段落，结尾给下一步",
            "",
            "## 用词",
            "- 多用具体名词和数字，少用形容词堆叠",
        ]
        return "\n".join(lines)

    lines.append(
        f"> 依据 {stats['docs']} 份文档、{stats['paragraphs']} 个段落的格式统计（未调用模型），可直接编辑。"
    )
    lines += ["", "## 语气"]
    if stats["short_ratio"] >= 0.6:
        lines.append(f"- 偏好短段落（{int(stats['short_ratio'] * 100)}% 的段落不超过 40 字），保持简洁直给")
    else:
        lines.append(f"- 段落偏长（平均 {stats['avg_len']} 字），可适当拆分以突出结论")
    if stats["cjk_ratio"] >= 0.9:
        lines.append("- 以中文写作为主，术语按原词保留")

    lines += ["", "## 结构"]
    if stats["numbered_ratio"] >= 0.25:
        lines.append(f"- 常用编号或项目符号组织内容（占 {int(stats['numbered_ratio'] * 100)}% 段落）")
    else:
        lines.append("- 以自然段为主，重要清单建议改成编号列出")
    if stats["heading_ratio"] >= 0.15:
        lines.append(f"- 会用小标题分节（占 {int(stats['heading_ratio'] * 100)}% 段落），便于快速扫读")

    lines += ["", "## 用词"]
    lines.append(f"- 段落平均 {stats['avg_len']} 字，保持同样密度，避免突然的长句堆叠")
    lines.append("- 优先使用具体名词、数字与动作动词，结论放段首")
    return "\n".join(lines)


# ---------- 服务 ----------


class ProfileService:
    def __init__(self, store=None, *, settings: dict | None = None, scan_provider=None, recorder=None):
        self.store = store or DbStore()
        self._settings = settings
        self._scan_provider = scan_provider
        self._recorder = recorder

    # -- 基础 --

    def settings(self) -> dict:
        if self._settings is not None:
            return self._settings
        from . import settings_store

        return settings_store.get_settings()

    def _q(self, sql: str, params: tuple = ()) -> list[dict]:
        return self.store.query(sql, params)

    def _x(self, sql: str, params: tuple = ()) -> int:
        return self.store.execute(sql, params)

    def _row_to_version(self, row: dict, *, with_content: bool = False) -> dict:
        data = {
            "id": row["id"],
            "kind": row["kind"],
            "kind_label": KINDS.get(row["kind"], row["kind"]),
            "version": row["version"],
            "source": row["source"],
            "source_label": SOURCE_LABELS.get(row["source"], row["source"]),
            "summary": row["summary"],
            "created_at": row["created_at"],
            "chars": len(row["content"] or ""),
            "lines": len((row["content"] or "").splitlines()),
        }
        if with_content:
            data["content"] = row["content"]
        return data

    def _latest_row(self, kind: str) -> dict | None:
        rows = self._q(
            "SELECT * FROM profile_versions WHERE kind=? ORDER BY version DESC LIMIT 1", (kind,)
        )
        return rows[0] if rows else None

    def ensure_seed(self, kind: str) -> None:
        _validate_kind(kind)
        if self._latest_row(kind):
            return
        try:
            self._x(
                "INSERT INTO profile_versions(kind, version, content, source, summary, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (kind, 1, SEED_CONTENT[kind], "seed", "内置示例初版，可直接编辑", _now()),
            )
        except sqlite3.IntegrityError:
            pass

    def current(self, kind: str) -> dict:
        _validate_kind(kind)
        self.ensure_seed(kind)
        row = self._latest_row(kind)
        return self._row_to_version(row, with_content=True)

    # -- 查询 --

    def versions(self, kind: str, limit: int = 100) -> list[dict]:
        _validate_kind(kind)
        self.ensure_seed(kind)
        limit = max(1, min(int(limit or 100), 300))
        rows = self._q(
            "SELECT * FROM profile_versions WHERE kind=? ORDER BY version DESC LIMIT ?", (kind, limit)
        )
        latest = self._latest_row(kind)
        items = []
        for row in rows:
            item = self._row_to_version(row)
            item["is_current"] = bool(latest and row["version"] == latest["version"])
            items.append(item)
        return items

    def get_version(self, kind: str, version: int) -> dict:
        _validate_kind(kind)
        rows = self._q(
            "SELECT * FROM profile_versions WHERE kind=? AND version=?", (kind, int(version))
        )
        if not rows:
            raise ProfileError("no_version", f"没有找到 v{version}", 404)
        return self._row_to_version(rows[0], with_content=True)

    def status(self) -> dict:
        kinds = {}
        for kind in KINDS:
            current = self.current(kind)
            count = self._q("SELECT COUNT(*) AS n FROM profile_versions WHERE kind=?", (kind,))[0]["n"]
            kinds[kind] = {
                "kind": kind,
                "kind_label": KINDS[kind],
                "version": current["version"],
                "content": current["content"],
                "source": current["source"],
                "source_label": current["source_label"],
                "summary": current["summary"],
                "created_at": current["created_at"],
                "versions_count": int(count or 0),
                "is_seed": current["source"] == "seed",
            }
        ctx = self._scan_context()
        return {
            "kinds": kinds,
            "generation": self.generation_status(),
            "scan": self._scan_summary(ctx),
        }

    def _scan_summary(self, ctx: dict | None) -> dict:
        if not ctx:
            return {"has_scan": False, "job_id": None, "total_docx": 0, "categories": []}
        counts = ctx.get("counts") or {}
        return {
            "has_scan": True,
            "job_id": ctx.get("job_id"),
            "work_dir": ctx.get("work_dir", ""),
            "total_docx": int(ctx.get("total_docx") or 0),
            "categories": [
                {"name": name, "count": count}
                for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
            ],
        }

    def _scan_context(self) -> dict | None:
        if self._scan_provider is not None:
            return self._scan_provider()
        try:
            return _default_scan_provider(self.settings())
        except Exception:  # noqa: BLE001 - 扫描结果不可读时按"未扫描"处理
            return None

    # -- 预览与写入 --

    def _preview(self, kind: str, content: str, *, source: str, summary: str = "") -> dict:
        text = _clean_content(content)
        current = self.current(kind)
        diff = diff_lines(current["content"], text)
        return {
            "kind": kind,
            "kind_label": KINDS[kind],
            "source": source,
            "source_label": SOURCE_LABELS.get(source, source),
            "base_version": current["version"],
            "current_version": current["version"],
            "content": text,
            "summary": summary,
            "diff": diff,
            "changed": diff["changed"],
        }

    def preview(self, kind: str, content: str) -> dict:
        _validate_kind(kind)
        return {"requires_confirm": True, "saved": False, "previews": [self._preview(kind, content, source="manual")]}

    def save(
        self,
        kind: str,
        content: str,
        *,
        base_version: int | None = None,
        summary: str = "",
        source: str = "manual",
    ) -> dict:
        _validate_kind(kind)
        if source not in {"manual", "model", "rule", "rollback"}:
            source = "manual"
        text = _clean_content(content)
        current = self.current(kind)
        if base_version is not None and int(base_version) != current["version"]:
            raise ProfileError(
                "conflict",
                f"当前已是 v{current['version']}，你的修改基于 v{base_version}，请刷新后再保存",
                409,
            )
        if text == current["content"]:
            raise ProfileError("no_change", "内容与当前版本一致，无需保存", 400)
        version = current["version"] + 1
        try:
            new_id = self._x(
                "INSERT INTO profile_versions(kind, version, content, source, summary, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (kind, version, text, source, (summary or "").strip()[:200], _now()),
            )
        except sqlite3.IntegrityError as exc:
            raise ProfileError("conflict", "版本号已被占用，请刷新后重试", 409) from exc
        row = self._q("SELECT * FROM profile_versions WHERE id=?", (new_id,))[0]
        return {
            "ok": True,
            "kind": kind,
            "kind_label": KINDS[kind],
            "version": version,
            "source": source,
            "source_label": SOURCE_LABELS.get(source, source),
            "created_at": row["created_at"],
            "versions_count": int(
                self._q("SELECT COUNT(*) AS n FROM profile_versions WHERE kind=?", (kind,))[0]["n"]
            ),
        }

    def rollback(self, kind: str, version: int, *, confirm: bool = False) -> dict:
        _validate_kind(kind)
        target = self.get_version(kind, version)
        current = self.current(kind)
        if target["content"] == current["content"]:
            raise ProfileError("no_change", f"v{version} 与当前内容一致，无需回滚", 400)
        preview = self._preview(kind, target["content"], source="rollback", summary=f"回滚到 v{version}")
        if not confirm:
            return {"requires_confirm": True, "saved": False, "previews": [preview]}
        result = self.save(
            kind,
            target["content"],
            base_version=current["version"],
            summary=f"回滚到 v{version}",
            source="rollback",
        )
        result["preview"] = preview
        return result

    # -- 生成 --

    def generation_status(self) -> dict:
        from .model_service import ModelService

        try:
            status = ModelService(settings=self.settings()).status()
        except Exception as exc:  # noqa: BLE001 - 模型层不可用不阻塞页面
            return {
                "available": False,
                "reason": f"模型层状态读取失败：{exc}",
                "channel": None,
                "channel_label": "",
                "model": "",
            }
        candidates = []
        blocked = []
        network_on = bool(self.settings().get("network", {}).get("enabled", True))
        for key in ("local", "external"):
            channel = status["channels"][key]
            if not channel["configured"]:
                continue
            if key == "external" and not network_on:
                blocked.append({**channel, "label": "联网总开关已关闭", "message": "外部通道被联网总开关拦截"})
                continue
            if channel["state"] not in {"unknown", "ok"}:
                blocked.append(channel)
                continue
            candidates.append((key, channel))
        if candidates:
            key, channel = candidates[0]
            return {
                "available": True,
                "reason": "",
                "channel": key,
                "channel_label": channel["channel_label"],
                "model": channel["model"],
                "state": channel["state"],
            }
        if blocked:
            labels = "；".join(f"{c['channel_label']}：{c['label']}" for c in blocked)
            reason = f"模型通道当前不可用（{labels}）。可在「模型层」检测连通性，或稍后重试。"
        else:
            reason = "尚未配置模型通道：请到「设置」填写 Ollama 模型名或 DeepSeek 密钥。"
        return {
            "available": False,
            "reason": f"{reason}生成入口暂不可用；仍可手动编辑，或用「从已扫描文档提取」。",
            "channel": None,
            "channel_label": "",
            "model": "",
        }

    def _require_scan(self) -> dict:
        ctx = self._scan_context()
        if not ctx or not int(ctx.get("total_docx") or 0):
            raise ProfileError(
                "no_scan",
                "还没有可用的扫描结果：请先到「归类结果」完成一次扫描，再进行提取或生成",
                400,
            )
        return ctx

    def _call_model(self, prompt: str, channel: str, acks: dict | None) -> tuple[str, dict]:
        from .model_service import ConsentRequired, ModelError, ModelService

        try:
            result = ModelService(settings=self.settings(), recorder=self._recorder).run(
                task="summarize", input=prompt, model_override=channel, acks=acks or {}
            )
        except ConsentRequired as exc:
            raise ProfileError(
                "consent_required", "继续前需要确认", 409, consent=exc.payload
            ) from exc
        except ModelError as exc:
            raise ProfileError("model_failed", exc.message, 503, details=exc.details) from exc
        content = normalize(result.get("content", ""))
        if not content:
            raise ProfileError("model_failed", "模型返回内容为空，未写入任何版本", 502)
        return content, result

    def _prompt_profile(self, ctx: dict) -> str:
        counts = "、".join(f"{name} {count} 份" for name, count in (ctx.get("counts") or {}).items())
        excerpts = []
        for doc in (ctx.get("docs") or [])[:5]:
            text = (doc.get("text") or "").strip()[:800]
            if text:
                excerpts.append(f"《{doc['rel_path']}》（{doc['category']}）\n{text}")
        excerpt_block = "\n\n".join(excerpts) if excerpts else "（未读取到正文，请只依据统计与文件名推断，并保持保守）"
        return (
            "你是个人工作画像蒸馏助手。请仅根据下面材料，输出「个人工作画像」，不要编造单位、人名或项目。\n"
            "格式要求：只输出条目化文本，用「## 关注领域」「## 工作方式」「## 判断偏好」三个小节，"
            "每节 2–3 条，每条以「- 」开头；不要解释、不要客套、不要代码块。\n\n"
            f"扫描统计：共 {ctx.get('total_docx')} 份 .docx；{counts or '暂无类别统计'}。\n\n"
            f"文档节选：\n{excerpt_block}"
        )

    def _prompt_style(self, ctx: dict, profile_text: str) -> str:
        excerpts = []
        for doc in (ctx.get("docs") or [])[:4]:
            text = (doc.get("text") or "").strip()[:600]
            if text:
                excerpts.append(f"《{doc['rel_path']}》\n{text}")
        excerpt_block = "\n\n".join(excerpts) if excerpts else "（未读取到正文，请依据画像给出保守的通用规则）"
        return (
            "你是写作风格蒸馏助手。根据下面的工作画像与文档节选，输出可直接执行的「写作风格」规则。\n"
            "格式要求：只输出条目化文本，用「## 语气」「## 结构」「## 用词」三个小节，"
            "每节 2–3 条，每条以「- 」开头；不要解释、不要客套、不要代码块。\n\n"
            f"当前工作画像：\n{profile_text[:1500]}\n\n"
            f"文档节选：\n{excerpt_block}"
        )

    def generate(self, kind: str, *, acks: dict | None = None) -> dict:
        if kind not in {"profile", "style", "both"}:
            raise ProfileError("bad_kind", "生成类型只能是 profile / style / both")
        info = self.generation_status()
        if not info["available"]:
            raise ProfileError("unavailable", info["reason"], 503)
        ctx = self._require_scan()
        channel = info["channel"]
        previews: list[dict] = []
        last_result: dict = {}
        if kind in {"profile", "both"}:
            content, result = self._call_model(self._prompt_profile(ctx), channel, acks)
            last_result = result
            previews.append(self._preview("profile", content, source="model", summary="模型两阶段蒸馏·第一阶段"))
        if kind in {"style", "both"}:
            profile_text = (
                previews[0]["content"] if kind == "both" else self.current("profile")["content"]
            )
            content, result = self._call_model(self._prompt_style(ctx, profile_text), channel, acks)
            last_result = result
            previews.append(self._preview("style", content, source="model", summary="模型两阶段蒸馏·第二阶段"))
        return {
            "requires_confirm": True,
            "saved": False,
            "channel": channel,
            "channel_label": last_result.get("channel_label", info["channel_label"]),
            "model": last_result.get("model", info["model"]),
            "degraded": bool(last_result.get("degraded")),
            "degrade_reasons": last_result.get("degrade_reasons") or [],
            "previews": previews,
        }

    def extract(self, kind: str) -> dict:
        _validate_kind(kind)
        ctx = self._require_scan()
        content = build_rule_profile(ctx) if kind == "profile" else build_rule_style(ctx)
        return {
            "requires_confirm": True,
            "saved": False,
            "channel": "rule",
            "channel_label": "本地规则（未调用模型）",
            "model": "",
            "previews": [self._preview(kind, content, source="rule", summary="依据最近一次扫描规则提取")],
        }
