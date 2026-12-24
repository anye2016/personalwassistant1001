"""目录扫描与归类（需求 A、N-4、N-9）。

设计要点：
- 扫描本身不依赖模型：先按文件名 + 正文关键词的规则归类；
- 模型增强可选（默认关闭），通道不可用时逐个文件回退规则并计数，绝不阻塞扫描；
- 全程只读工作目录，不新建、不移动、不修改任何文件，扫描结果只写入本机数据库；
- 分批处理，批间检查暂停标记；进程重启后遗留任务标记为「已中断」，可续跑。
"""

import html
import os
import re
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

from . import db, logging_service, settings_store

SUPPORTED_EXT = ".docx"
CATEGORY_OTHER = "其他"

# 顺序即优先级；文件名命中权重 3，正文命中权重 1
CATEGORIES: list[tuple[str, tuple[str, ...]]] = [
    ("合同与协议", ("合同", "协议", "合约", "条款", "保密", "法务", "签约", "续签", "违约")),
    ("方案与策划", ("方案", "策划", "计划", "规划", "提案", "蓝图", "设计", "设想")),
    ("报告与总结", ("报告", "总结", "复盘", "汇报", "周报", "月报", "季报", "年报", "分析")),
    ("会议与纪要", ("会议", "纪要", "议程", "例会", "讨论", "meeting", "minutes")),
    ("财务与预算", ("预算", "财务", "报销", "成本", "报价", "发票", "结算", "费用", "账目")),
    ("供应商与合作", ("供应商", "合作", "伙伴", "外包", "招标", "评估", "厂商", "采购")),
    ("人事与团队", ("招聘", "人事", "绩效", "培训", "团队", "组织", "员工", "简历", "考核")),
    ("制度与流程", ("制度", "流程", "规范", "手册", "标准", "权限", "审批", "指引")),
]
CATEGORY_NAMES = [name for name, _ in CATEGORIES] + [CATEGORY_OTHER]
CATEGORY_KEYWORDS = dict(CATEGORIES)

STATUS_LABELS = {
    "running": "扫描中",
    "paused": "已暂停",
    "done": "已完成",
    "interrupted": "已中断（可继续）",
    "failed": "扫描失败",
}
PHASE_LABELS = {
    "enumerating": "清点文件",
    "classifying": "归类中",
    "done": "已完成",
}
METHOD_LABELS = {"rule": "规则", "model": "模型", "fallback": "规则（模型回退）"}


class ScanError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code = code
        self.message = message
        self.status = status
        super().__init__(message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


class DocxError(Exception):
    """.docx 正文读取失败（文件损坏、加密或非标准结构）。"""


def _now() -> str:
    return db.now_iso()


# ---------- 正文读取与规则归类 ----------


def extract_docx_text(path: Path, max_chars: int = 6000) -> str:
    """用标准库读取 .docx 正文，不落盘、不依赖第三方库。"""
    try:
        with zipfile.ZipFile(path) as zf:
            if "word/document.xml" not in zf.namelist():
                raise DocxError("结构不完整（缺少正文部件），可能不是有效的 .docx")
            raw = zf.read("word/document.xml")
    except zipfile.BadZipFile as exc:
        raise DocxError("文件已损坏或不是有效的 .docx") from exc
    except KeyError as exc:
        raise DocxError("结构不完整（缺少正文部件）") from exc
    except (OSError, RuntimeError) as exc:
        raise DocxError(f"无法读取文件：{exc}") from exc

    xml = raw.decode("utf-8", "ignore")
    # 段落换行后再去标签，避免整篇粘成一段
    xml = xml.replace("</w:p>", "\n").replace("<w:br/>", "\n").replace("<w:tab/>", " ")
    text = re.sub(r"<[^>]+>", " ", xml)
    text = html.unescape(text)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text[:max_chars].strip()


def rule_classify(name: str, text: str) -> tuple[str, float, list[str]]:
    """文件名 + 正文关键词打分，返回（分类、置信度、命中词）。"""
    name_l = (name or "").lower()
    text_l = (text or "").lower()
    best = CATEGORY_OTHER
    best_score = 0
    best_hits: list[str] = []
    for category, keywords in CATEGORIES:
        hits = [kw for kw in keywords if kw in name_l or kw in text_l]
        if not hits:
            continue
        score = sum(3 if kw in name_l else 1 for kw in hits)
        if score > best_score:
            best, best_score, best_hits = category, score, hits
    if best_score == 0:
        return CATEGORY_OTHER, 0.2, []
    return best, round(min(0.95, 0.55 + 0.08 * best_score), 2), best_hits


def _match_category(content: str) -> str | None:
    content = (content or "").strip()
    if not content:
        return None
    first_line = content.splitlines()[0].strip(" 　:：。.，,")
    if first_line in CATEGORY_NAMES:
        return first_line
    for name in CATEGORY_NAMES:
        if name in content:
            return name
    return None


# ---------- 扫描运行器 ----------


class ScanRunner:
    """一个进程内只允许一个活动扫描；自检可创建独立实例。"""

    def __init__(
        self,
        settings: dict | None = None,
        *,
        log: bool = True,
        file_delay: float = 0.0,
        recorder=None,
    ):
        self._settings = settings
        self._log = log
        self._file_delay = max(0.0, float(file_delay or 0.0))
        self._recorder = recorder
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._job_id: int | None = None
        self._pause = threading.Event()
        self._stop = threading.Event()
        self._pause_ack = threading.Event()
        self._model_broken = False

    # ---------- 基础 ----------

    def settings(self) -> dict:
        return self._settings if self._settings is not None else settings_store.get_settings()

    def _log_op(self, summary: str, *, result: str = "ok", detail: dict | None = None) -> None:
        if self._log:
            logging_service.log_op("scan", result=result, summary=summary, detail=detail)

    def _job_row(self, job_id: int | None = None) -> dict | None:
        if job_id is None:
            rows = db.query("SELECT * FROM scan_jobs ORDER BY id DESC LIMIT 1")
        else:
            rows = db.query("SELECT * FROM scan_jobs WHERE id=?", (job_id,))
        return dict(rows[0]) if rows else None

    def _job_for_dir(self, work_dir: str) -> dict | None:
        rows = db.query("SELECT * FROM scan_jobs WHERE work_dir=? ORDER BY id DESC LIMIT 1", (work_dir,))
        return dict(rows[0]) if rows else None

    def _set_job(self, job_id: int, **fields) -> None:
        fields["updated_at"] = _now()
        columns = ", ".join(f"{key}=?" for key in fields)
        db.execute(f"UPDATE scan_jobs SET {columns} WHERE id=?", (*fields.values(), job_id))

    def _alive(self, job: dict | None) -> bool:
        return bool(
            job
            and self._thread is not None
            and self._thread.is_alive()
            and self._job_id == job["id"]
        )

    # ---------- 对外操作 ----------

    def start(
        self,
        *,
        work_dir: str | None = None,
        force: bool = False,
        use_model: bool | None = None,
        batch_size: int | None = None,
    ) -> dict:
        settings = self.settings()
        raw_dir = (work_dir if work_dir is not None else settings.get("work_dir") or "").strip()
        if not raw_dir:
            raise ScanError("no_work_dir", "请先选择工作目录，再开始扫描")
        path = Path(raw_dir).expanduser()
        if not path.is_dir():
            raise ScanError("work_dir_missing", "工作目录不存在或无法访问，请重新选择")
        canonical = str(path.resolve())

        with self._lock:
            current = self._job_row()
            if self._alive(current) and current["status"] in {"running", "paused"}:
                if force:
                    # 重扫：先让旧任务停下，避免它继续往已删除的任务里写行
                    self._stop.set()
                    self._pause.clear()
                    self._thread.join(timeout=3)
                    if self._thread.is_alive():
                        raise ScanError("busy", "上一个扫描任务正在停止，请稍后再试", 409)
                elif current["work_dir"] == canonical:
                    if current["status"] == "paused":
                        return self.resume()
                    return {"job": self.status(current["id"]), "reused": True}
                else:
                    raise ScanError("busy", "已有扫描任务在进行，请先暂停或等待完成", 409)

            if not force:
                resumable = self._job_for_dir(canonical)
                if resumable and resumable["status"] in {"paused", "interrupted"}:
                    return self.resume(resumable["id"])

            # 重扫：清空该目录旧任务与结果
            self._delete_dir_jobs(canonical)

            model_flag = bool(settings["scan"].get("use_model")) if use_model is None else bool(use_model)
            size = int(batch_size or settings["scan"].get("batch_size") or 25)
            size = max(1, min(size, 200))
            job_id = db.execute(
                "INSERT INTO scan_jobs(work_dir, status, phase, batch_size, use_model, started_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (canonical, "running", "enumerating", size, 1 if model_flag else 0, _now(), _now()),
            )
            self._job_id = job_id
            self._pause.clear()
            self._stop.clear()
            self._pause_ack.clear()
            self._model_broken = False
            self._thread = threading.Thread(
                target=self._run, args=(job_id,), name=f"lwa-scan-{job_id}", daemon=True
            )
            self._thread.start()
            self._log_op(
                "开始扫描工作目录",
                detail={"job_id": job_id, "work_dir": canonical, "use_model": model_flag},
            )
            return {"job": self.status(job_id), "reused": False}

    def pause(self, job_id: int | None = None) -> dict:
        with self._lock:
            job = self._job_row(job_id)
            if not job:
                raise ScanError("no_job", "还没有扫描任务")
            if job["status"] != "running":
                return self.status(job["id"])
            self._pause.set()
            self._set_job(job["id"], status="paused")
            current_id = job["id"]
        # 等线程确认已停在批间（正在进行的单个文件会先处理完）
        self._pause_ack.wait(2)
        return self.status(current_id)

    def resume(self, job_id: int | None = None) -> dict:
        with self._lock:
            job = self._job_row(job_id)
            if not job:
                raise ScanError("no_job", "还没有扫描任务，请先开始扫描")
            if job["status"] == "done":
                return {"job": self.status(job["id"]), "reused": True}
            if job["status"] == "failed":
                raise ScanError("job_failed", "上次扫描失败，请重新扫描", 409)
            self._pause.clear()
            self._stop.clear()
            if not self._alive(job):
                self._job_id = job["id"]
                self._pause_ack.clear()
                self._model_broken = False
                self._thread = threading.Thread(
                    target=self._run, args=(job["id"],), name=f"lwa-scan-{job['id']}", daemon=True
                )
                self._thread.start()
            self._set_job(job["id"], status="running", error=None)
            return {"job": self.status(job["id"]), "reused": True}

    # ---------- 状态与结果 ----------

    def status(self, job_id: int | None = None) -> dict:
        job = self._job_row(job_id)
        if not job:
            return {
                "has_job": False,
                "job_id": None,
                "status": "idle",
                "status_label": "尚未扫描",
                "phase": "idle",
                "phase_label": "尚未扫描",
                "work_dir": "",
                "total": 0,
                "supported": 0,
                "unsupported": 0,
                "excluded": 0,
                "excluded_dirs": 0,
                "processed": 0,
                "classified": 0,
                "pending": 0,
                "percent": 0,
                "classify_percent": 0,
                "batch_size": 0,
                "use_model": False,
                "model_used": 0,
                "model_fallback": 0,
                "current_file": "",
                "started_at": None,
                "finished_at": None,
                "error": None,
            }

        counts = {"pending": 0, "done": 0, "unsupported": 0, "excluded": 0}
        for row in db.query(
            "SELECT status, COUNT(*) AS n FROM scan_files WHERE job_id=? GROUP BY status", (job["id"],)
        ):
            counts[row["status"]] = int(row["n"])

        supported = counts["pending"] + counts["done"]
        total = supported + counts["unsupported"]
        processed = counts["done"] + counts["unsupported"]
        percent = int(round(processed / total * 100)) if total else (100 if job["status"] == "done" else 0)
        classify_percent = (
            int(round(counts["done"] / supported * 100)) if supported else (100 if job["status"] == "done" else 0)
        )
        model_used = db.query(
            "SELECT COUNT(*) AS n FROM scan_files WHERE job_id=? AND method='model'", (job["id"],)
        )[0]["n"]
        data = {
            "has_job": True,
            "job_id": job["id"],
            "status": job["status"],
            "status_label": STATUS_LABELS.get(job["status"], job["status"]),
            "phase": job["phase"],
            "phase_label": PHASE_LABELS.get(job["phase"], job["phase"]),
            "work_dir": job["work_dir"],
            "total": total,
            "supported": supported,
            "unsupported": counts["unsupported"],
            "excluded": counts["excluded"],
            "excluded_dirs": job["excluded_dirs"],
            "processed": processed,
            "classified": counts["done"],
            "pending": counts["pending"],
            "percent": percent,
            "classify_percent": classify_percent,
            "batch_size": job["batch_size"],
            "use_model": bool(job["use_model"]),
            "model_used": int(model_used or 0),
            "model_fallback": job["model_fallback"],
            "current_file": job["current_file"],
            "started_at": job["started_at"],
            "finished_at": job["finished_at"],
            "error": job["error"],
        }
        return data

    def summary(self, job_id: int | None = None) -> dict:
        job = self._job_row(job_id)
        status = self.status(job["id"] if job else None)
        if not job:
            return {"job": status, "categories": [], "unsupported": 0, "methods": {}}
        rows = db.query(
            "SELECT category, COUNT(*) AS n FROM scan_files WHERE job_id=? AND status='done' GROUP BY category",
            (job["id"],),
        )
        counts = {row["category"]: int(row["n"]) for row in rows}
        categories = [
            {"name": name, "count": counts.get(name, 0)}
            for name in CATEGORY_NAMES
            if counts.get(name, 0) > 0
        ]
        methods = {
            row["method"] or "rule": int(row["n"])
            for row in db.query(
                "SELECT method, COUNT(*) AS n FROM scan_files WHERE job_id=? AND status='done' GROUP BY method",
                (job["id"],),
            )
        }
        return {"job": status, "categories": categories, "unsupported": status["unsupported"], "methods": methods}

    def files(self, job_id: int | None = None, *, per_category: int = 300, unsupported_limit: int = 500) -> dict:
        job = self._job_row(job_id)
        if not job:
            return {
                "has_job": False,
                "categories": [],
                "unsupported": {"count": 0, "items": []},
                "excluded": {"count": 0, "reasons": []},
            }

        counts = {row["category"]: int(row["n"]) for row in db.query(
            "SELECT category, COUNT(*) AS n FROM scan_files WHERE job_id=? AND status='done' GROUP BY category",
            (job["id"],),
        )}
        categories = []
        for name in CATEGORY_NAMES:
            if not counts.get(name):
                continue
            rows = db.query(
                "SELECT rel_path, size, mtime, method, confidence, error FROM scan_files "
                "WHERE job_id=? AND status='done' AND category=? ORDER BY rel_path LIMIT ?",
                (job["id"], name, per_category),
            )
            categories.append(
                {
                    "name": name,
                    "count": counts[name],
                    "items": [dict(row) for row in rows],
                    "truncated": counts[name] > len(rows),
                }
            )

        unsupported_rows = db.query(
            "SELECT rel_path, ext, size, mtime, reason FROM scan_files "
            "WHERE job_id=? AND status='unsupported' ORDER BY rel_path LIMIT ?",
            (job["id"], unsupported_limit),
        )
        unsupported_total = db.query(
            "SELECT COUNT(*) AS n FROM scan_files WHERE job_id=? AND status='unsupported'", (job["id"],)
        )[0]["n"]
        reasons = [
            {"reason": row["reason"], "count": int(row["n"])}
            for row in db.query(
                "SELECT reason, COUNT(*) AS n FROM scan_files WHERE job_id=? AND status='excluded' "
                "GROUP BY reason ORDER BY n DESC",
                (job["id"],),
            )
        ]
        excluded_total = db.query(
            "SELECT COUNT(*) AS n FROM scan_files WHERE job_id=? AND status='excluded'", (job["id"],)
        )[0]["n"]
        return {
            "has_job": True,
            "job_id": job["id"],
            "status": job["status"],
            "categories": categories,
            "unsupported": {
                "count": int(unsupported_total or 0),
                "items": [dict(row) for row in unsupported_rows],
                "truncated": int(unsupported_total or 0) > len(unsupported_rows),
            },
            "excluded": {"count": int(excluded_total or 0), "reasons": reasons, "dirs": job["excluded_dirs"]},
        }

    def delete_jobs(self, job_ids: list[int]) -> None:
        for job_id in job_ids:
            db.execute("DELETE FROM scan_files WHERE job_id=?", (job_id,))
            db.execute("DELETE FROM scan_jobs WHERE id=?", (job_id,))

    # ---------- 内部：清点 ----------

    def _delete_dir_jobs(self, canonical: str) -> None:
        rows = db.query("SELECT id FROM scan_jobs WHERE work_dir=?", (canonical,))
        self.delete_jobs([int(row["id"]) for row in rows])

    def _wait_if_paused(self) -> None:
        if not self._pause.is_set():
            return
        self._pause_ack.set()
        while self._pause.is_set() and not self._stop.is_set():
            time.sleep(0.1)
        self._pause_ack.clear()

    def _run(self, job_id: int) -> None:
        try:
            job = self._job_row(job_id)
            if not job:
                return
            if job["phase"] == "enumerating":
                self._enumerate(job_id, Path(job["work_dir"]))
            if self._stop.is_set():
                return
            self._classify(job_id, Path(job["work_dir"]))
            if self._stop.is_set():
                return
            self._set_job(job_id, status="done", phase="done", current_file="", finished_at=_now())
            self._log_op(
                "扫描完成",
                detail={"job_id": job_id, "counts": {
                    key: value
                    for key, value in self.status(job_id).items()
                    if key in {"total", "supported", "unsupported", "excluded", "classified", "model_fallback"}
                }},
            )
        except Exception as exc:  # noqa: BLE001 - 后台任务需要记录所有异常
            self._set_job(job_id, status="failed", error=f"{type(exc).__name__}: {exc}", finished_at=_now())
            self._log_op("扫描失败", result="fail", detail={"job_id": job_id, "error": str(exc)})

    def _enumerate(self, job_id: int, work_dir: Path) -> None:
        settings = self.settings()
        scan_cfg = settings.get("scan", {})
        exclude_dirs = {str(name).strip().lower() for name in scan_cfg.get("exclude_dirs", []) if str(name).strip()}
        exclude_exts = {str(ext).strip().lower() for ext in scan_cfg.get("exclude_exts", []) if str(ext).strip()}
        max_bytes = int(float(scan_cfg.get("max_file_mb") or 20) * 1024 * 1024)

        # 续跑/重跑时先清空本任务旧行，保证清点结果幂等
        db.execute("DELETE FROM scan_files WHERE job_id=?", (job_id,))
        self._set_job(job_id, phase="enumerating", current_file="", error=None)

        rows: list[tuple] = []
        skipped_dirs = 0
        seen = 0

        def flush() -> None:
            nonlocal rows
            if not rows:
                return
            db.executemany(
                "INSERT OR REPLACE INTO scan_files(job_id, rel_path, ext, size, mtime, status, reason, category, method) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                rows,
            )
            rows = []

        for root, dirs, files in os.walk(work_dir, followlinks=False):
            self._wait_if_paused()
            if self._stop.is_set():
                return
            kept = []
            for name in sorted(dirs):
                if name.startswith(".") or name.lower() in exclude_dirs:
                    skipped_dirs += 1
                    continue
                kept.append(name)
            dirs[:] = kept

            for name in sorted(files):
                self._wait_if_paused()
                if self._stop.is_set():
                    return
                full = Path(root) / name
                try:
                    stat = full.lstat()
                except OSError:
                    continue
                seen += 1
                rel = os.path.relpath(full, work_dir).replace(os.sep, "/")
                ext = full.suffix.lower()
                size = int(stat.st_size)
                mtime = None
                try:
                    mtime = datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")
                except (OverflowError, ValueError):
                    mtime = None

                status = "pending"
                reason = ""
                if name.startswith("."):
                    status, reason = "excluded", "隐藏文件"
                elif name.startswith("~$"):
                    status, reason = "excluded", "Office 临时锁定文件"
                elif full.is_symlink():
                    status, reason = "excluded", "符号链接，未跟随读取"
                elif ext in exclude_exts:
                    status, reason = "excluded", f"命中排除后缀 {ext}"
                elif size > max_bytes:
                    status, reason = "excluded", f"超过单文件上限 {scan_cfg.get('max_file_mb')} MB"
                elif ext != SUPPORTED_EXT:
                    status, reason = "unsupported", "该格式 v1 不支持（仅支持 .docx）"

                rows.append((job_id, rel, ext, size, mtime, status, reason, "", ""))
                if len(rows) >= 100:
                    flush()
                    self._set_job(job_id, current_file=rel)

        flush()
        counts = {
            row["status"]: int(row["n"])
            for row in db.query(
                "SELECT status, COUNT(*) AS n FROM scan_files WHERE job_id=? GROUP BY status", (job_id,)
            )
        }
        supported = counts.get("pending", 0) + counts.get("done", 0)
        self._set_job(
            job_id,
            total=supported + counts.get("unsupported", 0),
            supported=supported,
            unsupported=counts.get("unsupported", 0),
            excluded=counts.get("excluded", 0),
            excluded_dirs=skipped_dirs,
            current_file="",
        )

    # ---------- 内部：归类 ----------

    def _classify(self, job_id: int, work_dir: Path) -> None:
        job = self._job_row(job_id)
        if not job:
            return
        batch_size = max(1, int(job["batch_size"] or 25))
        use_model = bool(job["use_model"])
        self._set_job(job_id, phase="classifying")

        while not self._stop.is_set():
            self._wait_if_paused()
            if self._stop.is_set():
                return
            rows = db.query(
                "SELECT id, rel_path FROM scan_files WHERE job_id=? AND status='pending' ORDER BY id LIMIT ?",
                (job_id, batch_size),
            )
            if not rows:
                break
            for row in rows:
                self._wait_if_paused()
                if self._stop.is_set():
                    return
                if self._file_delay:
                    time.sleep(self._file_delay)
                self._classify_one(job_id, work_dir, dict(row), use_model)
                self._set_job(job_id, current_file=row["rel_path"])
            self._set_job(job_id, processed=self.status(job_id)["processed"])

        self._set_job(job_id, current_file="")

    def _classify_one(self, job_id: int, work_dir: Path, row: dict, use_model: bool) -> None:
        abs_path = work_dir / row["rel_path"]
        text = ""
        error = None
        try:
            text = extract_docx_text(abs_path)
        except DocxError as exc:
            error = str(exc)

        category, confidence, _hits = rule_classify(Path(row["rel_path"]).name, text)
        method = "rule"

        if use_model:
            if self._model_broken:
                method = "fallback"
            else:
                model_category = self._ask_model(Path(row["rel_path"]).name, text)
                if model_category:
                    category, confidence, method = model_category, 0.8, "model"
                else:
                    # 首个文件失败即视为通道不可用，后续文件直接走规则，避免逐个等超时
                    self._model_broken = True
                    method = "fallback"
            if method == "fallback":
                db.execute(
                    "UPDATE scan_jobs SET model_fallback=model_fallback+1, updated_at=? WHERE id=?",
                    (_now(), job_id),
                )

        db.execute(
            "UPDATE scan_files SET status='done', category=?, method=?, confidence=?, error=? WHERE id=?",
            (category, method, confidence, error, row["id"]),
        )

    def _ask_model(self, name: str, text: str) -> str | None:
        """调用归类任务；任何异常都返回 None，由调用方回退规则。"""
        try:
            from .model_service import ModelService

            prompt = (
                "请为下面这份工作文档归类，只输出一个分类名称，不要解释。\n"
                f"可选分类：{'、'.join(CATEGORY_NAMES)}\n"
                f"文件名：{name}\n"
                f"正文节选：{text[:1200] or '（无正文）'}"
            )
            result = ModelService(settings=self.settings(), recorder=self._recorder).run(
                task="classify", input=prompt
            )
            return _match_category(result.get("content", ""))
        except Exception:  # noqa: BLE001 - 模型不可用一律回退规则
            return None


# ---------- 进程内单例 ----------

_RUNNER = ScanRunner()


def start(**kwargs) -> dict:
    return _RUNNER.start(**kwargs)


def pause(job_id: int | None = None) -> dict:
    return _RUNNER.pause(job_id)


def resume(job_id: int | None = None) -> dict:
    return _RUNNER.resume(job_id)


def status(job_id: int | None = None) -> dict:
    return _RUNNER.status(job_id)


def summary(job_id: int | None = None) -> dict:
    return _RUNNER.summary(job_id)


def files(job_id: int | None = None, **kwargs) -> dict:
    return _RUNNER.files(job_id, **kwargs)


def mark_interrupted() -> int:
    """服务启动时把上次遗留的「扫描中」标记为已中断，便于用户续跑。"""
    rows = db.query("SELECT COUNT(*) AS n FROM scan_jobs WHERE status='running'")
    count = int(rows[0]["n"] or 0) if rows else 0
    if count:
        db.execute(
            "UPDATE scan_jobs SET status='interrupted', current_file='', updated_at=? WHERE status='running'",
            (_now(),),
        )
    return count


def latest_job() -> dict | None:
    return _RUNNER._job_row()


def job_for_dir(work_dir: str) -> dict | None:
    return _RUNNER._job_for_dir(work_dir)


def empty_status() -> dict:
    """当前工作目录还没有任务时的空状态。"""
    return _RUNNER.status(-1)
