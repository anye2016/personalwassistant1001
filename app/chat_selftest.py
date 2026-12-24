"""M5 对话与 .docx 自检：会话持久化、上下文注入、模拟通道、中止与文档落盘。

自检使用系统临时目录内的独立 SQLite 库与临时目录，
不改动用户真实会话；模拟通道不访问互联网、不产生费用；
真实通信用例只连 127.0.0.1 上的模拟服务端，验证调用链路与提示词拼装。
"""

import copy
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from . import chat_service, docx_render, fsops, settings_store
from .chat_service import ChatError, ChatService, SqliteStore, _parse_outline_json
from .selftest import _StubHandler, _StubServer

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

PROFILE_TEXT = """# 个人工作画像

## 关注领域
- 供应商年度评估
- 预算与成本控制

## 判断偏好
- 优先考虑可执行性与风险，其次才是速度
"""

STYLE_TEXT = """# 写作风格

## 结构
- 先结论后依据
- 短段落，一段只说一件事
- 结尾给出下一步动作

## 语气
- 克制、直接
"""

ADVICE_QUESTION = "下季度供应商评估怎么推进？"


def _merge(base: dict, override: dict) -> dict:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


class _Ctx:
    def __init__(self, root: Path, base_url: str | None = None, server=None):
        self.root = root
        self.work = root / "work"
        self.output = self.work / "输出"
        self.todo = self.work / "待办"
        self.completed = self.work / "已完成"
        for path in (self.output, self.todo, self.completed):
            path.mkdir(parents=True, exist_ok=True)
        self.backup = root / "backups"
        self.base_url = base_url
        self.server = server
        self.stores: list[SqliteStore] = []
        self.logs: list[dict] = []
        self.model_calls: list[dict] = []

    # ---- 注入到 ChatService 的替身 ----

    def profiles(self) -> dict:
        return {
            "profile": {"version": 3, "content": PROFILE_TEXT, "source": "manual"},
            "style": {"version": 2, "content": STYLE_TEXT, "source": "manual"},
        }

    def logger(self, action, *, kind="file", result="ok", summary="", detail=None, undoable=False) -> int:
        self.logs.append(
            {
                "action": action,
                "kind": kind,
                "result": result,
                "summary": summary,
                "detail": dict(detail or {}),
                "undoable": bool(undoable),
            }
        )
        return len(self.logs)

    def recorder(self, **kwargs) -> int:
        self.model_calls.append(kwargs)
        return len(self.model_calls)

    # ---- 设置与服务 ----

    def settings(self, **overrides) -> dict:
        data = copy.deepcopy(settings_store.DEFAULTS)
        data["work_dir"] = str(self.work)
        data["dirs"] = {
            "todo": str(self.todo),
            "output": str(self.output),
            "completed": str(self.completed),
        }
        data["context_injection"] = True
        data["network"] = {"enabled": True}
        data["daily_cap"] = {"enabled": False, "cny": 5.0}
        data["routing"] = {key: "local" for key in data["routing"]}
        data["models"] = {
            "ollama": {"base_url": "http://127.0.0.1:1", "name": ""},
            "deepseek": {"base_url": "http://127.0.0.1:1", "name": "stub-model", "api_key": ""},
            "mock": {"enabled": True},
            "timeout_seconds": 5.0,
        }
        return _merge(data, overrides)

    def service(self, name: str, *, settings: dict | None = None, mock_delay: float = 0.0, **overrides) -> ChatService:
        store = SqliteStore(self.root / f"{name}.db")
        self.stores.append(store)
        return ChatService(
            store,
            settings=settings or self.settings(**overrides),
            profile_provider=self.profiles,
            backup_dir=self.backup,
            logger=self.logger,
            mock_delay=mock_delay,
            recorder=self.recorder,
        )

    def cleanup(self) -> None:
        for store in self.stores:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass


def _new_turn(ctx: _Ctx, name: str, text: str = ADVICE_QUESTION, **kwargs) -> tuple[ChatService, dict, dict]:
    svc = ctx.service(name, **kwargs)
    session = svc.create_session()
    result = svc.send(session["id"], text, client_msg_id=f"{name}-1")
    return svc, session, result


def _case_persist(ctx: _Ctx) -> str:
    svc, session, result = _new_turn(ctx, "persist")
    assert result["user_message"]["role"] == "user"
    assert result["assistant_message"]["role"] == "assistant"
    assert result["assistant_message"]["status"] == "ok"
    assert result["session"]["title"].startswith("下季度供应商评估"), result["session"]["title"]
    assistant = result["assistant_message"]
    assert assistant["mock"] is True and assistant["channel"] == "mock", assistant
    assert "未调用模型" in assistant["model"], assistant["model"]
    assert len(svc.get_session(session["id"])["messages"]) == 2

    # 同库新实例 = 模拟重启后仍可查看
    reopened = ctx.service("persist")
    detail = reopened.get_session(session["id"])
    assert len(detail["messages"]) == 2, detail
    sessions = reopened.list_sessions()
    assert sessions and sessions[0]["id"] == session["id"], sessions
    return "会话与两条消息落库；换一个服务实例（模拟重启）仍能读到会话列表与消息，首条消息自动生成标题"


def _case_context_on(ctx: _Ctx) -> str:
    svc = ctx.service("ctxon")
    session = svc.create_session()
    first = svc.send(session["id"], ADVICE_QUESTION, client_msg_id="ctx-1")
    context = first["context"]
    assert context["enabled"] is True, context
    assert context["profile"]["included"] is True and context["profile"]["version"] == 3, context["profile"]
    assert context["style"]["included"] is True and context["style"]["version"] == 2, context["style"]
    assert "画像 v3" in context["note"] and "风格 v2" in context["note"], context["note"]
    assert "供应商年度评估" in context["profile"]["excerpt"], context["profile"]

    second = svc.send(session["id"], "那下一步具体做什么？", client_msg_id="ctx-2")
    history = second["context"]["history"]
    assert history["included"] is True and history["count"] == 2, history
    assert {item["role"] for item in history["items"]} == {"user", "assistant"}, history
    return "默认开启：本次带入画像 v3、风格 v2，并列出第 2 轮的 2 条历史片段；界面可据此展示上下文明细"


def _case_context_off(ctx: _Ctx) -> str:
    settings = ctx.settings(context_injection=False)
    svc = ctx.service("ctxoff", settings=settings)
    session = svc.create_session()
    first = svc.send(session["id"], ADVICE_QUESTION, client_msg_id="off-1")
    context = first["context"]
    assert context["enabled"] is False, context
    assert context["profile"]["included"] is False and context["style"]["included"] is False, context
    assert context["history"]["count"] == 0, context

    recall = svc.send(session["id"], "复述我的写作风格第 3 条", client_msg_id="off-2")
    content = recall["assistant_message"]["content"]
    assert "上下文已关闭" in content, content
    assert "先结论后依据" not in content, "关闭后不应引用风格条目"
    assert "写作风格（当前 v" not in content, "关闭后不应引用风格版本"

    # 不重启服务，直接改开关后立即恢复
    settings["context_injection"] = True
    resumed = svc.send(session["id"], "复述我的写作风格第 3 条", client_msg_id="off-3")
    resumed_content = resumed["assistant_message"]["content"]
    assert resumed["context"]["enabled"] is True
    assert "先结论后依据" in resumed_content, resumed_content
    return "关闭后上下文明细为空、复述请求不再引用风格且提示已关闭；改回开关后同一服务实例立即恢复，无需重启"


def _case_four_elements(ctx: _Ctx) -> str:
    _, _, result = _new_turn(ctx, "four")
    content = result["assistant_message"]["content"]
    for marker in ("问题理解", "方案 A", "方案 B", "推荐与理由", "下一步"):
        assert marker in content, f"缺少「{marker}」：{content}"
    assert result["assistant_message"]["source_type"] == "chat"
    assert result["assistant_message"]["is_intel"] is False
    return "「新事情」类提问的回复包含问题理解、2 个可选方案、推荐与理由、下一步动作；source_type=chat"


def _case_clarify(ctx: _Ctx) -> str:
    _, _, result = _new_turn(ctx, "clarify", "怎么办？")
    content = result["assistant_message"]["content"]
    assert "需要先确认" in content, content
    assert "## 可选方案" not in content, "信息不足时不应直接给方案"
    assert result["assistant_message"]["meta"]["reply_kind"] == "clarify", result["assistant_message"]["meta"]
    return "信息不足时先列 3 个澄清问题，不编造结论、不直接给方案"


def _case_intel(ctx: _Ctx) -> str:
    _, _, result = _new_turn(ctx, "intel", "今天有什么市场动态？")
    message = result["assistant_message"]
    assert message["source_type"] == "chat" and message["is_intel"] is False, message
    assert "不冒充" in message["content"], message["content"]
    detail = ctx.service("intel").get_session(result["session"]["id"])
    assert all(item["is_intel"] is False for item in detail["messages"])
    return "询问市场动态时明确说明未接入情报模块；消息 source_type 固定为 chat，界面不会出现「今日情报」标注"


def _case_abort(ctx: _Ctx) -> str:
    svc = ctx.service("abort", mock_delay=1.0)
    session = svc.create_session()
    captured: dict = {}

    def run():
        captured["result"] = svc.send(session["id"], "帮我规划一下年度预算", client_msg_id="abort-1")

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.25)
    chat_service.request_cancel(session["id"])
    thread.join(timeout=5)
    assert not thread.is_alive(), "中止后生成线程未结束"
    result = captured.get("result") or {}
    assert result.get("aborted") is True, result
    assistant = result["assistant_message"]
    assert assistant["status"] == "aborted" and assistant["content"] == "", assistant
    detail = svc.get_session(session["id"])
    assert [item["role"] for item in detail["messages"]] == ["user", "assistant"], detail
    assert detail["messages"][0]["content"] == "帮我规划一下年度预算", "中止不应丢失用户输入"
    return "生成中可中止：回复标记为 aborted 且不保存内容，用户消息完整保留，会话仍可继续"


def _case_idempotent(ctx: _Ctx) -> str:
    svc = ctx.service("retry")
    session = svc.create_session()
    first = svc.send(session["id"], ADVICE_QUESTION, client_msg_id="same-id")
    second = svc.send(session["id"], ADVICE_QUESTION, client_msg_id="same-id")
    assert first["user_message"]["id"] == second["user_message"]["id"], "同一 client_msg_id 不应重复插入"
    detail = svc.get_session(session["id"])
    user_messages = [item for item in detail["messages"] if item["role"] == "user"]
    assistant_messages = [item for item in detail["messages"] if item["role"] == "assistant"]
    assert len(user_messages) == 1 and len(assistant_messages) == 2, detail["messages"]
    return "确认/重试场景携带同一 client_msg_id 时复用原用户消息，不重复插入，也不丢输入"


def _case_real_stub(ctx: _Ctx) -> str:
    settings = ctx.settings(
        models={
            "ollama": {"base_url": ctx.base_url or "http://127.0.0.1:1", "name": "stub-model"},
            "deepseek": {"base_url": "http://127.0.0.1:1", "name": "stub-model", "api_key": ""},
            "mock": {"enabled": False},
            "timeout_seconds": 5.0,
        },
    )
    svc, _, result = _new_turn(ctx, "real", **{"settings": settings})
    assistant = result["assistant_message"]
    assert assistant["mock"] is False and assistant["channel"] == "local", assistant
    assert "本地模型响应" in assistant["content"], assistant["content"]
    payload = (ctx.server.last_payload if ctx.server else None) or {}
    prompt_text = "\n".join(str(item.get("content", "")) for item in payload.get("messages", []))
    assert "先结论后依据" in prompt_text, "真实通道提示词未带入写作风格"
    assert "供应商年度评估" in prompt_text, "真实通道提示词未带入个人画像"
    assert any(call.get("task") == "ideate" for call in ctx.model_calls), ctx.model_calls
    return "配置本地通道后走真实调用链（本机模拟服务端）：未降级、未使用模拟回复，提示词带入画像与风格"


def _case_fail_keep_input(ctx: _Ctx) -> str:
    settings = ctx.settings(
        models={
            "ollama": {"base_url": "http://127.0.0.1:1", "name": "stub-model"},
            "deepseek": {"base_url": "http://127.0.0.1:1", "name": "stub-model", "api_key": ""},
            "mock": {"enabled": False},
            "timeout_seconds": 3.0,
        },
    )
    svc = ctx.service("failkeep", settings=settings)
    session = svc.create_session()
    try:
        svc.send(session["id"], "帮我评估一下供应商", client_msg_id="fail-1")
        raise AssertionError("通道不可用时应当失败")
    except ChatError as exc:
        assert exc.code in {"local_failed", "no_channel"}, exc.code
    messages = svc.get_session(session["id"])["messages"]
    assert [item["role"] for item in messages] == ["user"], messages
    assert messages[0]["content"] == "帮我评估一下供应商", "失败后用户输入必须保留"
    return "真实通道不可用且模拟通道关闭时报错明确；用户消息已落库，可在界面重试而不丢输入"


def _case_docx_structure(ctx: _Ctx) -> str:
    svc, session, _ = _new_turn(ctx, "docx")
    result = svc.create_docx(session["id"], target="output")
    path = Path(result["path"])
    assert path.exists() and path.parent == ctx.output, result
    assert path.name.endswith(".docx"), result
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        for required in (
            "[Content_Types].xml",
            "_rels/.rels",
            "word/document.xml",
            "word/styles.xml",
            "docProps/core.xml",
        ):
            assert required in names, required
        root = ElementTree.fromstring(archive.read("word/document.xml"))
        texts = [node.text or "" for node in root.iter(f"{W_NS}t")]
        assert result["title"] in texts, result["title"]
        for heading in result["sections"]:
            assert heading in texts, f"缺少分节：{heading}"
        assert root.find(f".//{W_NS}sectPr") is not None, "缺少页面设置"
        assert "Heading1" in archive.read("word/styles.xml").decode("utf-8")
    rows = svc.store().query("SELECT * FROM doc_outputs")
    assert len(rows) == 1 and rows[0]["path"] == result["path"], rows
    return f"生成 {len(result['sections'])} 个分节的 .docx：zip 结构完整、标题与分节可见、含页面设置，产出记录已入库"


def _case_docx_style(ctx: _Ctx) -> str:
    svc, session, _ = _new_turn(ctx, "docxstyle")
    result = svc.create_docx(session["id"], target="todo")
    assert result["target_role"] == "todo", result
    assert Path(result["path"]).parent == ctx.todo, result
    assert result["style_version"] == 2, result
    assert result["sections"][0] == "结论", result["sections"]
    assert "下一步" in result["sections"], result["sections"]
    assert result["outline_source"] == "mock" and "未调用模型" in result["outline_note"], result
    return "写作风格生效：先结论的设定让首节为「结论」，并保留「下一步」；也可直接保存到待办目录"


def _case_docx_scope(ctx: _Ctx) -> str:
    svc, session, _ = _new_turn(ctx, "docxscope")
    try:
        svc.create_docx(session["id"], target="completed")
        raise AssertionError("归档目录不应允许新文档")
    except ChatError as exc:
        assert exc.code == "out_of_scope", exc.code
    try:
        svc.create_docx(session["id"], filename="../../evil.docx")
        raise AssertionError("文件名不应允许路径分隔符")
    except ChatError as exc:
        assert exc.code == "bad_name", exc.code
    result = svc.create_docx(session["id"], title="季度/评估:计划", target="output")
    name = Path(result["path"]).name
    assert "/" not in name and ":" not in name, name
    assert Path(result["path"]).parent == ctx.output, result
    assert result["truncated"] is False
    return "只允许输出目录 / 待办目录；归档目录与带路径分隔符的文件名被拒绝，非法字符自动替换为 _"


def _case_docx_backup(ctx: _Ctx) -> str:
    svc, session, _ = _new_turn(ctx, "docxbackup")
    first = svc.create_docx(session["id"], filename="年度总结.docx", target="output")
    assert first["backup"] is None, first
    second = svc.create_docx(session["id"], filename="年度总结.docx", target="output")
    assert second["backup"] and Path(second["backup"]).exists(), second
    assert Path(second["backup"]).parent == ctx.backup, second
    write_logs = [item for item in ctx.logs if item["action"] == "file_write" and item["result"] == "ok"]
    assert write_logs and write_logs[-1]["detail"]["backup"] == second["backup"], write_logs[-1]
    leftovers = list(ctx.output.glob("*.tmp")) + list(ctx.output.glob(".*.tmp"))
    assert not leftovers, leftovers
    return "覆盖同名文件前先备份到本地备份目录，日志 detail.backup 可查；写入后无临时文件残留（原子写）"


def _case_write_errors(ctx: _Ctx) -> str:
    assert "权限" in fsops.write_error_message(PermissionError(13, "Permission denied"))
    assert "磁盘空间" in fsops.write_error_message(OSError(28, "No space left on device"))
    assert "不存在" in fsops.write_error_message(FileNotFoundError(2, "No such file or directory"))

    blocker = ctx.root / "blocker"
    blocker.write_text("x", encoding="utf-8")
    settings = ctx.settings()
    settings["dirs"]["output"] = str(blocker / "out")
    svc = ctx.service("writefail", settings=settings)
    session = svc.create_session()
    svc.send(session["id"], ADVICE_QUESTION, client_msg_id="wf-1")
    try:
        svc.create_docx(session["id"], target="output")
        raise AssertionError("上级不是目录时应写入失败")
    except ChatError as exc:
        assert exc.code == "write_failed", exc.code
        assert "目标路径" in exc.message or "写入文件失败" in exc.message, exc.message
    return "权限 / 磁盘 / 路径异常都翻译成可操作提示；上级不是目录时保存失败但不静默"


def _case_no_dir(ctx: _Ctx) -> str:
    settings = ctx.settings()
    settings["dirs"]["output"] = ""
    svc = ctx.service("nodir", settings=settings)
    session = svc.create_session()
    svc.send(session["id"], ADVICE_QUESTION, client_msg_id="nd-1")
    try:
        svc.create_docx(session["id"], target="output")
        raise AssertionError("未设置输出目录时应拒绝")
    except ChatError as exc:
        assert exc.code == "no_dir" and "输出目录" in exc.message, exc.to_dict()
    return "未设置输出目录时拒绝保存，并提示先去选择工作目录或填写目录名"


def _case_reveal(ctx: _Ctx) -> str:
    svc, session, _ = _new_turn(ctx, "reveal")
    result = svc.create_docx(session["id"], filename="reveal.docx")
    opened = svc.reveal(result["path"], dry_run=True)
    assert opened["ok"] is True and opened["folder"] == str(ctx.output), opened
    outside = ctx.root / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    try:
        svc.reveal(str(outside), dry_run=True)
        raise AssertionError("允许目录之外的路径不应打开")
    except ChatError as exc:
        assert exc.code == "out_of_scope", exc.code
    try:
        svc.reveal(str(ctx.output / "missing.docx"), dry_run=True)
        raise AssertionError("不存在的文件应提示")
    except ChatError as exc:
        assert exc.code == "not_found", exc.code
    return "「打开所在位置」只允许三处落盘目录内的文件；越界与文件不存在分别给出明确提示（自检不真正拉起文件管理器）"


def _case_outline_json(ctx: _Ctx) -> str:
    fenced = '```json\n{"title":"季度评估","sections":[{"heading":"结论","paragraphs":["先做小步验证"],"bullets":[]}]}\n```'
    parsed = _parse_outline_json(fenced)
    assert parsed and parsed["title"] == "季度评估", parsed
    assert parsed["sections"][0]["heading"] == "结论"
    assert _parse_outline_json("完全不是 JSON") is None
    normalized = docx_render.normalize_outline({"title": "", "sections": []})
    assert normalized["title"] == "对话文档" and normalized["sections"], normalized
    return "模型大纲解析兼容代码块包裹与异常输出；空大纲会被规范成可渲染的最小结构"


_CASES = [
    ("persist", "会话与消息持久化", _case_persist),
    ("context_on", "上下文注入默认开启与明细", _case_context_on),
    ("context_off", "关闭注入后的行为与恢复", _case_context_off),
    ("four_elements", "建议四要素", _case_four_elements),
    ("clarify", "信息不足先追问", _case_clarify),
    ("intel", "不冒充今日情报", _case_intel),
    ("abort", "生成中可中止", _case_abort),
    ("idempotent", "重试不重复插入", _case_idempotent),
    ("real_stub", "真实通道链路与提示词", _case_real_stub),
    ("fail_keep_input", "失败不丢输入", _case_fail_keep_input),
    ("docx_structure", "docx 结构与分节", _case_docx_structure),
    ("docx_style", "docx 符合写作风格", _case_docx_style),
    ("docx_scope", "越界写入被拒绝", _case_docx_scope),
    ("docx_backup", "覆盖前备份与原子写", _case_docx_backup),
    ("write_errors", "写入失败可操作提示", _case_write_errors),
    ("no_dir", "未设置目录提示", _case_no_dir),
    ("reveal", "打开所在位置边界", _case_reveal),
    ("outline_json", "大纲解析容错", _case_outline_json),
]


def run_selftest() -> dict:
    started = time.perf_counter()
    server = _StubServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    cases: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="lwa-chat-") as tmp:
        ctx = _Ctx(Path(tmp), base_url, server)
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
            server.shutdown()
            server.server_close()

    passed = sum(1 for case in cases if case["passed"])
    return {
        "ok": passed == len(cases),
        "total": len(cases),
        "passed": passed,
        "failed": len(cases) - passed,
        "duration_ms": int((time.perf_counter() - started) * 1000),
        "cases": cases,
        "environment": {
            "store": "系统临时目录内的独立 SQLite 库与临时工作目录，自检后删除；不改动真实会话与文件",
            "model_scope": "默认使用本地模拟通道；真实通信用例只连 127.0.0.1 上的模拟服务端，未访问互联网",
            "note": "自检验证会话持久化、上下文注入开关、建议结构、中止、docx 渲染与原子写、越界拒绝与错误提示",
        },
    }
