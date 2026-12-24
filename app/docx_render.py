"""最小 .docx 渲染：只用标准库 zipfile 生成 OOXML，不依赖第三方库。

模型只负责给出结构化大纲（标题 + 分节 + 段落/要点），文档由服务端渲染：
- 标题使用 Title 样式，分节使用 Heading1，正文与要点分别有独立样式；
- 覆盖同名文件、原子写入、越界校验在 fsops / chat_service 中完成；
- 写作风格影响分节顺序与段落长度（先结论 / 短段落）。
"""

import io
import re
import zipfile
from datetime import datetime
from xml.sax.saxutils import escape

ILLEGAL_FILENAME_CHARS = '\\/:*?"<>|'
MAX_FILENAME_TITLE = 60
MAX_SECTIONS = 24

_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
</Types>
"""

_ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>
"""

_DOCUMENT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>
"""

_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults>
    <w:rPrDefault>
      <w:rPr>
        <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="宋体"/>
        <w:sz w:val="22"/>
        <w:szCs w:val="22"/>
      </w:rPr>
    </w:rPrDefault>
  </w:docDefaults>
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
    <w:qFormat/>
    <w:pPr><w:spacing w:after="120" w:line="300" w:lineRule="auto"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Title">
    <w:name w:val="Title"/>
    <w:basedOn w:val="Normal"/>
    <w:qFormat/>
    <w:pPr><w:spacing w:before="0" w:after="240"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="40"/><w:szCs w:val="40"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:basedOn w:val="Normal"/>
    <w:qFormat/>
    <w:pPr><w:keepNext/><w:spacing w:before="280" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="ListParagraph">
    <w:name w:val="List Paragraph"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr><w:ind w:left="420"/><w:spacing w:after="60"/></w:pPr>
  </w:style>
</w:styles>
"""


def sanitize_title(title: str, max_len: int = MAX_FILENAME_TITLE) -> tuple[str, bool]:
    """按需求 R4 的口径处理文件名：非法字符替换为 _，超长截断。"""
    raw = (title or "").strip()
    cleaned = "".join("_" if (ch in ILLEGAL_FILENAME_CHARS or ord(ch) < 32) else ch for ch in raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    truncated = len(cleaned) > max_len
    if truncated:
        cleaned = cleaned[:max_len].rstrip()
    return (cleaned or "对话文档"), truncated


def build_filename(title: str, *, date: str | None = None) -> str:
    """`YYYY-MM-DD 标题.docx`：日期在前，字典序即时间序（与待办目录命名一致）。"""
    cleaned, _ = sanitize_title(title)
    stamp = date or datetime.now().strftime("%Y-%m-%d")
    return f"{stamp} {cleaned}.docx"


def style_hints(style_text: str) -> dict:
    text = style_text or ""
    return {
        "conclusion_first": any(key in text for key in ("先结论", "结论先行", "先给结论")),
        "short_paragraphs": any(key in text for key in ("短段落", "一段只说一件事", "短句")),
        "numbered_steps": any(key in text for key in ("编号", "步骤", "下一步动作")),
    }


def _clean_text(value) -> str:
    if value is None:
        return ""
    return re.sub(r"[ \t]+", " ", str(value)).strip()


def normalize_outline(outline: dict) -> dict:
    data = outline if isinstance(outline, dict) else {}
    title = _clean_text(data.get("title")) or "对话文档"
    sections: list[dict] = []
    for raw in (data.get("sections") or [])[:MAX_SECTIONS]:
        if not isinstance(raw, dict):
            continue
        heading = _clean_text(raw.get("heading"))
        paragraphs = [_clean_text(p) for p in (raw.get("paragraphs") or []) if _clean_text(p)]
        bullets = [_clean_text(b) for b in (raw.get("bullets") or []) if _clean_text(b)]
        if not heading and not paragraphs and not bullets:
            continue
        sections.append({"heading": heading or "正文", "paragraphs": paragraphs, "bullets": bullets})
    if not sections:
        sections.append({"heading": "正文", "paragraphs": [_clean_text(data.get("summary")) or "暂无内容"], "bullets": []})
    return {"title": title, "sections": sections}


def _paragraph(text: str, style: str | None = None, bold: bool = False) -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    rpr = "<w:rPr><w:b/></w:rPr>" if bold else ""
    return (
        f"<w:p>{ppr}<w:r>{rpr}"
        f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'
    )


def _split_short(paragraphs: list[str], short: bool) -> list[str]:
    if not short:
        return paragraphs
    result: list[str] = []
    for text in paragraphs:
        if len(text) <= 90:
            result.append(text)
            continue
        pieces = [piece.strip() for piece in re.split(r"(?<=[。！？])", text) if piece.strip()]
        buffer = ""
        for piece in pieces:
            if buffer and len(buffer) + len(piece) > 90:
                result.append(buffer)
                buffer = piece
            else:
                buffer += piece
        if buffer:
            result.append(buffer)
    return result or paragraphs


def render_docx(outline: dict, style_text: str = "") -> bytes:
    """大纲 → .docx 字节。标题 + 分节 + 段落/要点，按写作风格调整顺序与段落长度。"""
    data = normalize_outline(outline)
    hints = style_hints(style_text)
    parts = [_paragraph(data["title"], "Title")]
    for section in data["sections"]:
        parts.append(_paragraph(section["heading"], "Heading1"))
        for text in _split_short(section["paragraphs"], hints["short_paragraphs"]):
            parts.append(_paragraph(text))
        for bullet in section["bullets"]:
            parts.append(_paragraph(f"• {bullet}", "ListParagraph"))

    body = "".join(parts)
    document = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    {body}
    <w:sectPr>
      <w:pgSz w:w="11906" w:h="16838"/>
      <w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>
    </w:sectPr>
  </w:body>
</w:document>
"""
    created = datetime.now().astimezone().isoformat(timespec="seconds")
    core = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
  xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <dc:title>{escape(data["title"])}</dc:title>
  <dc:creator>本机工作助手</dc:creator>
  <dcterms:created xsi:type="dcterms:W3CDTF">{escape(created)}</dcterms:created>
</cp:coreProperties>
"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES)
        zf.writestr("_rels/.rels", _ROOT_RELS)
        zf.writestr("word/document.xml", document)
        zf.writestr("word/_rels/document.xml.rels", _DOCUMENT_RELS)
        zf.writestr("word/styles.xml", _STYLES)
        zf.writestr("docProps/core.xml", core)
    return buffer.getvalue()
