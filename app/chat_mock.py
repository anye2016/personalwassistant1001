"""模拟对话通道：在没有真实模型可用时，用本地规则生成可控、可自检的回复。

明确边界：
- 每条模拟回复都会在界面上标注「模拟通道 · 未调用模型」，不会冒充真实模型输出；
- 不生成、也不标注任何「今日情报」内容（`source_type` 固定为 chat）；
- 回复结构按验收口径组织：问题理解 / ≥2 个方案 / 推荐与理由 / 下一步；信息不足先追问。
"""

import re

ADVICE_HINTS = (
    "怎么",
    "如何",
    "要不要",
    "该不该",
    "方案",
    "建议",
    "计划",
    "推进",
    "评估",
    "选择",
    "怎么办",
    "帮我",
    "安排",
    "规划",
    "取舍",
    "下一步",
    "写一份",
    "写个",
    "起草",
    "决策",
)
_CLARIFY_RE = re.compile(r"^(怎么办|如何|帮我|有什么建议|给点建议|怎么处理)[？?]?$")
_STYLE_RECALL_RE = re.compile(r"(复述|列出|说说).*(风格)|(风格).*(第\s*\d+\s*[条点])")


def _topic(text: str) -> str:
    cleaned = (text or "").strip().strip("。！？!? \t\n")
    for prefix in ("请帮我", "帮我", "我想", "想请教一下", "请问", "我该", "如何", "怎么"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    cleaned = cleaned.strip("，,。 ")
    if len(cleaned) > 28:
        return cleaned[:28] + "…"
    return cleaned or "这件事"


def style_rules(style_text: str) -> list[str]:
    """从写作风格正文里抽取可复述的条目（列表行或编号行）。"""
    rules: list[str] = []
    for raw in (style_text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(">"):
            continue
        match = re.match(r"^(?:[-*]\s+|\d+[.、]\s*)", line)
        if match:
            rule = line[match.end() :].strip()
        elif len(line) <= 40:
            rule = line
        else:
            continue
        if rule and rule not in rules:
            rules.append(rule)
        if len(rules) >= 6:
            break
    return rules


def analyze(text: str) -> dict:
    t = (text or "").strip()
    lowered = t.lower()
    if "情报" in t or ("市场" in t and any(key in t for key in ("动态", "消息", "今天", "今日", "新闻", "走势"))):
        kind = "intel_question"
    elif _STYLE_RECALL_RE.search(t) or ("风格" in t and "复述" in t):
        kind = "style_recall"
    elif len(t) < 8 or _CLARIFY_RE.match(t) or ("不知道" in t and len(t) < 20):
        kind = "clarify"
    elif any(hint in t for hint in ADVICE_HINTS) or (len(t) >= 10 and t.endswith(("？", "?"))):
        kind = "advice"
    else:
        kind = "general"
    return {"kind": kind, "topic": _topic(t), "text": t, "lower": lowered}


def _advice(analysis: dict, context: dict, style_text: str) -> str:
    topic = analysis["topic"]
    hints = context.get("hints") or {}
    lines: list[str] = []
    if hints.get("conclusion_first"):
        lines += ["## 结论", "建议先按方案 A 小步验证，拿到反馈后再决定是否扩大范围。", ""]
    lines += ["## 问题理解", f"- 你关心的是「{topic}」。"]
    profile = context.get("profile") or {}
    if context.get("enabled") and profile.get("included"):
        lines.append(f"- 已带入个人工作画像 v{profile.get('version')}：判断时优先看可执行性与风险，再考虑速度。")
    history = context.get("history") or {}
    if context.get("enabled") and history.get("count"):
        lines.append(f"- 已参考本会话前 {history['count']} 条消息，尽量与上文结论保持一致。")
    lines += [
        "",
        "## 可选方案",
        "### 方案 A：小步验证",
        "- 做法：先做一个最小可交付版本，约 1–2 天拿到第一轮反馈，再决定是否扩大。",
        "- 适合：信息还不完整、时间紧、需要尽快验证方向。",
        "### 方案 B：一次做全",
        "- 做法：先补齐全部约束和资源，再一次性推进到完整方案。",
        "- 适合：目标与边界已经明确、返工成本高、可以接受更长周期。",
        "",
        "## 推荐与理由",
        "推荐方案 A：先拿到真实反馈，能尽早暴露假设错误；等方向确认后再投入方案 B 的资源，"
        "整体返工风险更低。",
        "",
        "## 下一步",
        "1. 用一句话写清目标、时间节点和必须满足的约束。",
        "2. 列出方案 A 的最小交付物，并指定一个负责人。",
        "3. 约定一个复盘时间点，根据结果决定是否切换到方案 B。",
    ]
    return "\n".join(lines)


def _clarify(analysis: dict) -> str:
    return "\n".join(
        [
            "## 需要先确认",
            f"要针对「{analysis['topic']}」给出可执行建议，还缺这几项信息：",
            "1. 你希望达到的结果是什么？",
            "2. 有没有时间节点或必须满足的约束（预算、人员、合规）？",
            "3. 目前已经做到哪一步、手上有什么材料？",
            "",
            "补充后我再给至少两个方案、推荐理由和下一步动作。",
        ]
    )


def _intel_question() -> str:
    return "\n".join(
        [
            "## 说明",
            "本轮对话没有接入每日情报模块，也没有今天的批次数据；下面的判断只基于你提供的材料和通用知识，"
            "不冒充「今日情报」。",
            "",
            "## 你可以这样做",
            "1. 把要判断的市场信息或材料贴进来，我基于材料做分析。",
            "2. 每日情报功能在后续里程碑交付，届时会明确标注来源与批次。",
            "",
            "## 下一步",
            "1. 告诉我具体关注的市场、产品或公司。",
            "2. 我按「要点 + 一句建议」的方式给出判断依据。",
        ]
    )


def _style_recall(analysis: dict, context: dict, style_text: str) -> str:
    if not context.get("enabled") or not (context.get("style") or {}).get("included"):
        return "\n".join(
            [
                "## 上下文已关闭",
                "当前「上下文注入」已关闭，我不会读取你的画像与写作风格，因此无法复述。",
                "",
                "可在对话页顶部重新开启，开启后立即生效、无需重启服务。",
            ]
        )
    rules = style_rules(style_text)
    version = (context.get("style") or {}).get("version")
    lines = [f"## 你的写作风格（当前 v{version}）"]
    if rules:
        lines += [f"{index}. {rule}" for index, rule in enumerate(rules, start=1)]
    else:
        lines.append("风格内容当前为空，请到「画像与风格」页补充。")
    lines += ["", "以上内容来自「画像与风格」页的写作风格，本次已注入上下文。"]
    return "\n".join(lines)


def _general(analysis: dict) -> str:
    return "\n".join(
        [
            "## 回复",
            f"收到：「{analysis['topic']}」。",
            "",
            "## 下一步",
            "1. 如果要出主意，补充目标、时间节点和约束，我会给出至少两个方案与推荐理由。",
            "2. 如果要写文档，等结论确定后点「保存为 .docx」，我会先出大纲再由服务端渲染文档。",
        ]
    )


def mock_reply(text: str, context: dict, style_text: str) -> dict:
    analysis = analyze(text)
    kind = analysis["kind"]
    if kind == "advice":
        content = _advice(analysis, context, style_text)
    elif kind == "clarify":
        content = _clarify(analysis)
    elif kind == "intel_question":
        content = _intel_question()
    elif kind == "style_recall":
        content = _style_recall(analysis, context, style_text)
    else:
        content = _general(analysis)
    return {"content": content, "kind": kind, "topic": analysis["topic"]}


def _parse_sections(content: str) -> list[dict]:
    sections: list[dict] = []
    current: dict | None = None
    for raw in (content or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("## "):
            current = {"heading": line[3:].strip(), "paragraphs": [], "bullets": []}
            sections.append(current)
            continue
        if line.startswith("### "):
            if current is None:
                current = {"heading": "正文", "paragraphs": [], "bullets": []}
                sections.append(current)
            current["paragraphs"].append(line[4:].strip())
            continue
        if line.startswith(("- ", "* ")):
            if current is not None:
                current["bullets"].append(line[2:].strip())
            continue
        numbered = re.match(r"^\d+[.、]\s*(.+)$", line)
        if numbered:
            if current is not None:
                current["bullets"].append(numbered.group(1).strip())
            continue
        if current is None:
            current = {"heading": "正文", "paragraphs": [], "bullets": []}
            sections.append(current)
        current["paragraphs"].append(line)
    return [section for section in sections if section["paragraphs"] or section["bullets"]]


def mock_outline(title: str, reply_content: str, style_text: str) -> dict:
    """把对话回复整理成文档大纲：标题 + 分节，按写作风格调整结构。"""
    sections = _parse_sections(reply_content)
    hints = _style_hints(style_text)
    if hints["conclusion_first"]:
        conclusion = next((s for s in sections if s["heading"] in ("推荐与理由", "推荐", "结论")), None)
        if conclusion is not None and not any(s["heading"] == "结论" for s in sections):
            first = (conclusion["paragraphs"] or conclusion["bullets"] or ["见下文推荐方案。"])[0]
            sections.insert(0, {"heading": "结论", "paragraphs": [first], "bullets": []})
    if not any(section["heading"] == "下一步" for section in sections):
        sections.append(
            {
                "heading": "下一步",
                "paragraphs": ["确认文档内容后，补充负责人与时间节点，再进入执行。"],
                "bullets": [],
            }
        )
    return {"title": title or "对话文档", "sections": sections}


def _style_hints(style_text: str) -> dict:
    text = style_text or ""
    return {
        "conclusion_first": any(key in text for key in ("先结论", "结论先行", "先给结论")),
        "short_paragraphs": any(key in text for key in ("短段落", "一段只说一件事", "短句")),
    }
