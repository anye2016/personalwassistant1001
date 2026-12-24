"""M3 扫描与归类自检：在临时目录里生成真实 .docx / 其它格式，验证扫描链路。

覆盖：清点与排除规则、非 .docx 显式提示、规则归类、分批处理、暂停冻结与续跑、
重扫清空旧结果、模型不可用时逐个回退规则、扫描期间服务可响应、扫描不写工作目录。
自检不访问互联网，也不依赖真实 Ollama / DeepSeek。
"""

import copy
import os
import tempfile
import time
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from . import db, scan_service, settings_store
from .scan_service import ScanError, ScanRunner

_DOC_HEAD = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
)
_DOC_TAIL = "</w:body></w:document>"
_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    "</Types>"
)


def make_docx(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(
        f"<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>" for line in (text or "").splitlines() or [""]
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES)
        zf.writestr("word/document.xml", _DOC_HEAD + body + _DOC_TAIL)


def _snapshot(root: Path) -> dict[str, tuple[int, int]]:
    """记录目录下所有文件的大小与 mtime，用于验证扫描没有写入。"""
    result = {}
    for current, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            path = Path(current) / name
            try:
                stat = path.lstat()
            except OSError:
                continue
            result[str(path.relative_to(root))] = (stat.st_size, stat.st_mtime_ns)
    return result


class _Ctx:
    def __init__(self, root: Path):
        self.root = root
        self.runners: list[ScanRunner] = []
        self.job_ids: list[int] = []
        self.model_calls: list[dict] = []

    def recorder(self, **kwargs) -> int:
        self.model_calls.append(kwargs)
        return len(self.model_calls)

    def settings(self, work_dir: Path | None = None, **overrides) -> dict:
        s = copy.deepcopy(settings_store.DEFAULTS)
        s["work_dir"] = str(work_dir or "")
        s["network"] = {"enabled": True}
        s["daily_cap"] = {"enabled": False, "cny": 5.0}
        s["routing"] = {key: "local" for key in s["routing"]}
        s["models"] = {
            "ollama": {"base_url": "http://127.0.0.1:1", "name": "stub-model"},
            "deepseek": {"base_url": "http://127.0.0.1:1", "name": "stub-model", "api_key": ""},
            "timeout_seconds": 5.0,
        }
        s["scan"] = {
            "exclude_dirs": [".git", "node_modules"],
            "exclude_exts": [".tmp"],
            "max_file_mb": 1.0,
            "batch_size": 2,
            "use_model": False,
        }
        for key, value in overrides.items():
            if isinstance(value, dict) and isinstance(s.get(key), dict):
                s[key].update(value)
            else:
                s[key] = value
        return s

    def dir(self, name: str) -> Path:
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def runner(self, settings: dict, **kwargs) -> ScanRunner:
        runner = ScanRunner(settings, log=False, recorder=self.recorder, **kwargs)
        self.runners.append(runner)
        return runner

    def track(self, result: dict) -> dict:
        job = result["job"]
        if job.get("job_id") and job["job_id"] not in self.job_ids:
            self.job_ids.append(job["job_id"])
        return job

    def cleanup(self) -> None:
        for runner in self.runners:
            runner._stop.set()
            runner._pause.clear()
            if runner._thread is not None:
                runner._thread.join(timeout=2)
        if self.job_ids:
            ScanRunner().delete_jobs(self.job_ids)


def _wait(runner: ScanRunner, job_id: int, timeout: float = 60.0, until=None) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = runner.status(job_id)
        if until is not None and until(status):
            return status
        if until is None and status["status"] in {"done", "failed"}:
            return status
        time.sleep(0.05)
    raise AssertionError(f"等待扫描状态超时（job {job_id}）")


def _wait_classified(runner: ScanRunner, job_id: int, at_least: int, timeout: float = 30.0) -> dict:
    return _wait(runner, job_id, timeout=timeout, until=lambda st: st["classified"] >= at_least or st["status"] == "failed")


def _fixture(ctx: _Ctx, name: str) -> Path:
    wd = ctx.dir(name)
    make_docx(wd / "合同" / "采购框架协议-2026.docx", "本合同就采购事宜约定如下条款。\n保密义务与违约责任。")
    make_docx(wd / "会议" / "周例会纪要-0321.docx", "会议议程：项目进度同步。\n讨论下一步分工。")
    make_docx(wd / "财务" / "2026年度预算表.docx", "预算编制说明，成本与费用汇总。")
    make_docx(wd / "供应商" / "供应商年度评估报告.docx", "评估结论：继续合作。")
    make_docx(wd / "杂项" / "随手记.docx", "今天天气不错，出去走走。")
    (wd / "说明.txt").parent.mkdir(parents=True, exist_ok=True)
    (wd / "说明.txt").write_text("纯文本，v1 不支持", encoding="utf-8")
    (wd / "表格.xlsx").write_bytes(b"PK\x03\x04fake-xlsx")
    (wd / "node_modules" / "不应扫描.docx").parent.mkdir(parents=True, exist_ok=True)
    make_docx(wd / "node_modules" / "不应扫描.docx", "会议纪要：这个文件不该被扫描。")
    make_docx(wd / ".git" / "ignore.docx", "会议纪要：这个文件也不该被扫描。")
    make_docx(wd / "~$临时锁定.docx", "会议纪要：Office 临时文件。")
    (wd / "草稿.tmp").write_text("temp", encoding="utf-8")
    make_docx(wd / ".hidden.docx", "会议纪要：隐藏文件。")
    big = wd / "超大文档.docx"
    big.write_bytes(b"0" * int(1.2 * 1024 * 1024))
    return wd


def _case_basic(ctx: _Ctx) -> str:
    wd = _fixture(ctx, "basic")
    before = _snapshot(wd)
    runner = ctx.runner(ctx.settings(wd))
    job = ctx.track(runner.start())
    status = _wait(runner, job["job_id"])
    assert status["status"] == "done", status
    assert status["total"] == 7, status["total"]  # 5 个可读 .docx + 2 个非 .docx
    assert status["supported"] == 5, status["supported"]
    assert status["unsupported"] == 2, status["unsupported"]
    assert status["classified"] == 5, status["classified"]
    assert status["percent"] == 100, status["percent"]
    assert status["excluded"] == 4, status["excluded"]  # 超大 / Office 临时 / .tmp / 隐藏
    assert status["excluded_dirs"] == 2, status["excluded_dirs"]  # node_modules / .git

    result = runner.files(job["job_id"])
    by_name = {}
    for group in result["categories"]:
        for item in group["items"]:
            by_name[item["rel_path"]] = group["name"]
    expected = {
        "合同/采购框架协议-2026.docx": "合同与协议",
        "会议/周例会纪要-0321.docx": "会议与纪要",
        "财务/2026年度预算表.docx": "财务与预算",
        "供应商/供应商年度评估报告.docx": "供应商与合作",
        "杂项/随手记.docx": "其他",
    }
    for rel, category in expected.items():
        assert by_name.get(rel) == category, f"{rel} 归到 {by_name.get(rel)}，期望 {category}"
    assert not any("node_modules" in rel or ".git/" in rel for rel in by_name), "排除目录不应出现在结果里"

    after = _snapshot(wd)
    assert before == after, "扫描不应对工作目录产生任何写入或改动"
    return (
        f"共 7 个待判定文件（5 个 .docx + 2 个不支持），排除 4 个文件与 2 个目录；"
        "5 个 .docx 分类全部符合预期，工作目录文件清单与 mtime 前后一致"
    )


def _case_unsupported(ctx: _Ctx) -> str:
    wd = ctx.dir("unsupported")
    (wd / "方案.docx").parent.mkdir(parents=True, exist_ok=True)
    make_docx(wd / "方案.docx", "方案与计划。")
    for name in ("说明.txt", "数据.xlsx", "演示.pptx", "归档.zip", "readme"):
        (wd / name).write_bytes(b"x")
    before = _snapshot(wd)
    runner = ctx.runner(ctx.settings(wd))
    job = ctx.track(runner.start())
    status = _wait(runner, job["job_id"])
    assert status["status"] == "done", status
    result = runner.files(job["job_id"])
    unsupported = result["unsupported"]
    assert unsupported["count"] == 5, unsupported["count"]
    assert len(unsupported["items"]) == 5, len(unsupported["items"])
    assert unsupported["truncated"] is False
    names = {item["rel_path"] for item in unsupported["items"]}
    assert {"说明.txt", "数据.xlsx", "演示.pptx", "归档.zip", "readme"} == names, names
    assert all("不支持" in item["reason"] for item in unsupported["items"])
    assert result["categories"] and result["categories"][0]["name"] != "其他"
    assert _snapshot(wd) == before
    return "非 .docx 文件（含无后缀文件）全部列入「未读取文件」清单，原因明确为 v1 不支持"


def _case_pause_resume(ctx: _Ctx) -> str:
    wd = ctx.dir("pause")
    for index in range(40):
        make_docx(wd / "会议" / f"会议纪要-{index:02d}.docx", "会议议程与讨论。")
    runner = ctx.runner(ctx.settings(wd), file_delay=0.03)
    job = ctx.track(runner.start())
    _wait_classified(runner, job["job_id"], 2)
    paused = runner.pause(job["job_id"])
    assert paused["status"] == "paused", paused["status"]
    frozen = paused["classified"]
    time.sleep(0.6)
    still = runner.status(job["job_id"])
    assert still["status"] == "paused", still["status"]
    assert still["classified"] == frozen, f"暂停后仍继续处理（{frozen} → {still['classified']}）"
    resumed = ctx.track(runner.resume(job["job_id"]))
    assert resumed["status"] in {"running", "done"}
    done = _wait(runner, job["job_id"])
    assert done["status"] == "done", done
    assert done["classified"] == 40, done["classified"]
    return f"暂停时已处理 {frozen}/40 并保持冻结，继续后补完剩余文件，最终 40/40"


def _case_interrupted_resume(ctx: _Ctx) -> str:
    wd = ctx.dir("interrupt")
    for index in range(30):
        make_docx(wd / "会议" / f"会议纪要-{index:02d}.docx", "会议议程与讨论。")
    runner = ctx.runner(ctx.settings(wd), file_delay=0.02)
    job = ctx.track(runner.start())
    _wait_classified(runner, job["job_id"], 2)
    runner.pause(job["job_id"])
    # 模拟进程退出：线程终止、状态置为「已中断」
    runner._stop.set()
    runner._thread.join(timeout=3)
    db.execute("UPDATE scan_jobs SET status='interrupted' WHERE id=?", (job["job_id"],))
    status = runner.status(job["job_id"])
    assert status["status"] == "interrupted", status["status"]
    resumed = ctx.track(runner.resume(job["job_id"]))
    assert resumed["status"] in {"running", "done"}
    done = _wait(runner, job["job_id"])
    assert done["status"] == "done", done
    assert done["classified"] == 30, done["classified"]
    return "中断后保留进度，续跑补齐剩余文件，最终 30/30"


def _case_rescan_clears(ctx: _Ctx) -> str:
    wd = ctx.dir("rescan")
    for index in range(3):
        make_docx(wd / f"报告-{index}.docx", "季度总结与复盘。")
    runner = ctx.runner(ctx.settings(wd))
    first = ctx.track(runner.start())
    _wait(runner, first["job_id"])
    second = ctx.track(runner.start(force=True))
    assert second["job_id"] != first["job_id"], "重扫应创建新任务"
    done = _wait(runner, second["job_id"])
    assert done["status"] == "done", done
    rows = db.query("SELECT COUNT(*) AS n FROM scan_jobs WHERE work_dir=?", (str(wd.resolve()),))
    assert int(rows[0]["n"]) == 1, f"同一目录只保留一份结果，实际 {rows[0]['n']}"
    old = db.query("SELECT COUNT(*) AS n FROM scan_files WHERE job_id=?", (first["job_id"],))
    assert int(old[0]["n"]) == 0, "旧任务的文件行应被清空"
    return "重扫创建新任务并清空旧结果，同一目录只保留最新一份"


def _case_rule_only(ctx: _Ctx) -> str:
    wd = ctx.dir("rules")
    for name in ("合同-框架协议.docx", "会议纪要.docx", "预算-2026.docx", "供应商评估.docx", "随手记.docx"):
        make_docx(wd / name, "正文内容。")
    runner = ctx.runner(ctx.settings(wd))
    job = ctx.track(runner.start())
    done = _wait(runner, job["job_id"])
    assert done["status"] == "done", done
    assert done["model_used"] == 0, done["model_used"]
    assert done["model_fallback"] == 0, done["model_fallback"]
    result = runner.summary(job["job_id"])
    assert result["methods"].get("rule") == 5, result["methods"]
    assert not ctx.model_calls, "未开启模型增强时不应产生任何模型调用"
    return "默认只用规则归类：5 个文件全部由规则判定，无模型调用、无费用"


def _case_model_degrade(ctx: _Ctx) -> str:
    wd = ctx.dir("degrade")
    for name in ("合同-框架协议.docx", "会议纪要.docx", "预算-2026.docx", "供应商评估.docx"):
        make_docx(wd / name, "正文内容。")
    runner = ctx.runner(ctx.settings(wd), file_delay=0.0)
    job = ctx.track(runner.start(use_model=True))
    done = _wait(runner, job["job_id"], timeout=30)
    assert done["status"] == "done", done
    assert done["classified"] == 4, done["classified"]
    assert done["model_fallback"] == 4, done["model_fallback"]
    result = runner.summary(job["job_id"])
    assert result["methods"].get("fallback") == 4, result["methods"]
    assert ctx.model_calls, "应实际尝试过模型通道"
    assert all(call.get("result") == "fail" for call in ctx.model_calls), "通道不可用时应记录失败"
    by_name = {item["rel_path"]: group["name"] for group in runner.files(job["job_id"])["categories"] for item in group["items"]}
    assert by_name.get("合同-框架协议.docx") == "合同与协议", by_name
    assert by_name.get("会议纪要.docx") == "会议与纪要", by_name
    return (
        f"开启模型增强但通道不可用：首个文件失败后停止重试，其余直接走规则，"
        f"4 个文件全部有分类（回退 {done['model_fallback']} 次），扫描未中断"
    )


def _case_no_workdir(ctx: _Ctx) -> str:
    runner = ctx.runner(ctx.settings(None))
    try:
        runner.start()
        raise AssertionError("没有工作目录时应拒绝扫描")
    except ScanError as exc:
        assert exc.code == "no_work_dir", exc.code
        return "未选择工作目录时明确拒绝（no_work_dir），不会静默扫描其它位置"


def _case_responsive(ctx: _Ctx) -> str:
    wd = ctx.dir("responsive")
    for index in range(60):
        make_docx(wd / f"报告-{index:02d}.docx", "季度总结与复盘。")
    runner = ctx.runner(ctx.settings(wd), file_delay=0.01)
    job = ctx.track(runner.start())
    _wait_classified(runner, job["job_id"], 3)
    worst_status = 0.0
    worst_db = 0.0
    for _ in range(5):
        started = time.perf_counter()
        state = runner.status(job["job_id"])
        worst_status = max(worst_status, time.perf_counter() - started)
        started = time.perf_counter()
        db.query("SELECT COUNT(*) AS n FROM scan_files WHERE job_id=?", (job["job_id"],))
        worst_db = max(worst_db, time.perf_counter() - started)
        assert state["status"] in {"running", "paused"}, state["status"]
        time.sleep(0.05)
    done = _wait(runner, job["job_id"], timeout=60)
    assert done["status"] == "done", done
    assert done["classified"] == 60, done["classified"]
    assert worst_status < 1.0 and worst_db < 1.0, f"扫描期间响应变慢：{worst_status:.3f}s / {worst_db:.3f}s"
    return f"扫描进行中进度查询与数据库读写均正常（最慢 {worst_status * 1000:.0f} ms），任务最终完成 60/60"


_CASES = [
    ("basic", "清点、排除规则与规则归类", _case_basic),
    ("unsupported", "非 .docx 显式提示与清单", _case_unsupported),
    ("pause_resume", "暂停冻结与继续", _case_pause_resume),
    ("interrupted_resume", "中断后续跑", _case_interrupted_resume),
    ("rescan_clears", "重扫清空旧结果", _case_rescan_clears),
    ("rule_only", "默认纯规则、不依赖模型", _case_rule_only),
    ("model_degrade", "模型不可用回退规则", _case_model_degrade),
    ("no_workdir", "未选目录时拒绝扫描", _case_no_workdir),
    ("responsive", "扫描期间服务可响应", _case_responsive),
]


def run_selftest() -> dict:
    started = time.perf_counter()
    cases: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="lwa-scan-") as tmp:
        ctx = _Ctx(Path(tmp))
        try:
            for case_id, title, func in _CASES:
                try:
                    detail = func(ctx) or ""
                    cases.append({"id": case_id, "title": title, "passed": True, "detail": detail, "error": None})
                except AssertionError as exc:
                    cases.append(
                        {"id": case_id, "title": title, "passed": False, "detail": "", "error": str(exc) or "断言失败"}
                    )
                except Exception as exc:  # noqa: BLE001 - 自检需要收集所有异常
                    cases.append(
                        {
                            "id": case_id,
                            "title": title,
                            "passed": False,
                            "detail": "",
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
        finally:
            ctx.cleanup()

    passed = sum(1 for case in cases if case["passed"])
    return {
        "ok": passed == len(cases),
        "total": len(cases),
        "passed": passed,
        "failed": len(cases) - passed,
        "duration_ms": int((time.perf_counter() - started) * 1000),
        "cases": cases,
        "environment": {
            "temp_root": "系统临时目录（自检结束后自动删除）",
            "network_scope": "未访问互联网；模型回退用例只连接 127.0.0.1:1（必然失败）",
            "note": "自检在临时目录生成真实 .docx 验证扫描；不写工作目录，结果写入本机数据库后清理",
        },
    }
