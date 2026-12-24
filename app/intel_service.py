"""每日情报：来源抓取 + 模型层选题/合并/提炼 + 触发与补跑。

对应需求说明 v0.4：第 4 章（4.1 ~ 4.4）、8.3 D-A ~ D-C、N-2 / N-4 / N-7、R2 / R10 / R13 / R14 / D2 / D5 / D6。

边界：
- 只抓取配置里已填写 URL 的启用来源，不跟随列表页外链，不编造来源；
- 代码只做抓取、正文片段截取、日期过滤、URL/标题去重与失败兜底；
  选题、同一事件合并、提炼要点、写「对用户意味着什么」全部交给模型层；
- 档位来自来源配置（source_tier），主题来自来源配置（topic），模型不参与档位判定；
- 提炼按重任务路由：默认 DeepSeek，不可用降级 Ollama，两者都不可用才回退本地规则并标注原因；
- 调用前预估费用，调用后记录实际 tokens / 费用 / 耗时，全部写入批次与操作日志；
- 联网总开关关闭时不发起任何抓取或模型调用；
- 同一自然日只生成一次，手动刷新只读库，不重复消耗模型调用；
- 不做历史回看入口，库内保留 30 天用于去重与排障。
"""

import html
import json
import re
import sqlite3
import threading
import urllib.error
import urllib.request
from datetime import date as date_cls, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree

from . import config, logging_service, settings_store
from .db import now_iso
from .model_service import estimate_tokens

MAX_ITEMS = 5
MIN_ITEMS = 3
MAX_PER_SOURCE = 8
MAX_CANDIDATES = 20
SNIPPET_CHARS = 200
PARSE_LIMIT = 200
PREFETCH_MAX_AGE_MINUTES = 90
FETCH_TIMEOUT = 10
MAX_BYTES = 2 * 1024 * 1024
ARTICLE_TIMEOUT = 6
ARTICLE_MAX_BYTES = 200 * 1024
ARTICLE_FETCH_LIMIT = 12
RETENTION_DAYS = 30
MOCK_MODEL_LABEL = "本地规则兜底（模拟通道·未调用模型）"
TRIGGER_LABELS = {"scheduled": "定时触发", "startup": "启动补跑", "manual": "手动重新判定"}
TIER_LABELS = {1: "一档", 2: "二档", 3: "三档"}
TOPIC_LABELS = settings_store.TOPIC_LABELS
TOPIC_PRIORITY = settings_store.TOPIC_PRIORITY

INTEL_INSTRUCTIONS = (
    "你在为单人工作助手挑选并整理每日情报。输入是一批候选新闻（标题、来源、时间、正文片段）。\n"
    "规则：\n"
    "1) 只保留财经与能源内容（能源政策、能源企业动态），剔除时政、社会、体育、娱乐等；\n"
    "2) 同一事件的多条候选合并为一条，indexes 列出所有相关候选编号；\n"
    "3) 能源政策、能源企业动态优先，财经作为补充；最多 5 条，尽量不少于 3 条；\n"
    "4) points 用 1~3 句讲清事实与关键数字，不超过 100 字，不照抄标题；\n"
    "5) advice 只写一句「对用户意味着什么」，结合用户画像与进行中待办，不要泛泛而谈；\n"
    "6) topic 取 finance / energy_policy / energy_company，不要判断档位，也不要新增候选。\n"
    '只输出 JSON：{"items":[{"indexes":[1,2],"title":"...","topic":"energy_policy",'
    '"points":"...","advice":"..."}]}，不要解释、不要 Markdown 代码块。'
)

_GENERATE_LOCK = threading.Lock()


class IntelError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code = code
        self.message = message
        self.status = status
        super().__init__(message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


class FetchedItem:
    __slots__ = ("title", "url", "summary", "published")

    def __init__(self, title: str, url: str, summary: str = "", published: str = ""):
        self.title = title
        self.url = url
        self.summary = summary
        self.published = published


# 从文章 URL 里取发布日期：day = 精确到日，month = 只到月（如 gov.cn 专题按 /202612/content_… 归档）
_DATE_RULES = (
    (re.compile(r"/n1/(20\d\d)/(\d\d)(\d\d)/"), "day"),
    (re.compile(r"/t(20\d\d)(\d\d)(\d\d)_"), "day"),
    (re.compile(r"/(20\d\d)/(\d\d)/(\d\d)/"), "day"),
    (re.compile(r"/(20\d\d)(\d\d)(\d\d)/[0-9a-f]{16,}"), "day"),
    (re.compile(r"/(20\d\d)(\d\d)/content_\d+\.htm"), "month"),
)


def item_date(url: str) -> tuple[date_cls | None, str]:
    """返回（发布日期, 精度）。取不到日期时返回 (None, "")，不猜。"""
    for pattern, precision in _DATE_RULES:
        matched = pattern.search(url or "")
        if not matched:
            continue
        try:
            if precision == "day":
                return date_cls(int(matched.group(1)), int(matched.group(2)), int(matched.group(3))), "day"
            return date_cls(int(matched.group(1)), int(matched.group(2)), 1), "month"
        except ValueError:
            return None, ""
    return None, ""


def is_fresh(published: date_cls | None, precision: str, today: date_cls, max_age_days: int) -> bool:
    """旧稿判定：无日期不判死；只到月的按「当月或上月」放行。"""
    if published is None or max_age_days <= 0:
        return True
    if precision == "month":
        months = (today.year - published.year) * 12 + (today.month - published.month)
        return months <= 1
    return (today - published).days <= max_age_days


def topic_allowed(text: str, rule: dict) -> bool:
    """主题兜底过滤：命中排除词即丢弃，再要求命中本主题至少一个关键词；关键词为空则不过滤。"""
    if not rule or not rule.get("enabled"):
        return True
    lowered = (text or "").lower()
    if any(str(word).lower() in lowered for word in (rule.get("exclude") or []) if str(word).strip()):
        return False
    include = [str(word).lower() for word in (rule.get("include") or []) if str(word).strip()]
    if not include:
        return True
    return any(word in lowered for word in include)


def topic_rule(intel_cfg: dict, topic: str) -> dict:
    """按来源主题取对应的关键词组：财经用 finance 组，能源政策/企业共用 energy 组。"""
    rule = intel_cfg.get("topic_filter") or {}
    group = "energy" if str(topic or "").startswith("energy") else "finance"
    topics = rule.get("topics") if isinstance(rule.get("topics"), dict) else {}
    include = topics.get(group)
    if include is None:
        # 兼容旧版单一 include 字段
        include = rule.get("include") or []
    return {
        "enabled": bool(rule.get("enabled")),
        "include": include,
        "exclude": rule.get("exclude") or [],
    }


def _decode(raw: bytes, charset: str) -> str:
    if not charset or charset.lower() in ("iso-8859-1", "ascii"):
        head = raw[:8192].decode("ascii", errors="ignore").lower()
        found = re.search(r'charset=["\']?([\w-]+)', head)
        if found:
            charset = found.group(1)
    try:
        return raw.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def fetch_article_text(url: str) -> str:
    """抓文章页正文片段：超时 6 秒、最多 200KB、取段落前 200 字，失败返回空串。"""
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 LocalWorkAssistant/1.0",
            "Accept-Language": "zh-CN,zh;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=ARTICLE_TIMEOUT) as response:
            raw = response.read(ARTICLE_MAX_BYTES)
            charset = response.headers.get_content_charset() or ""
        text = _decode(raw, charset)
    except Exception:  # noqa: BLE001 - 正文抓取失败不影响候选本身
        return ""
    text = re.sub(r"(?is)<(script|style|nav|header|footer)[^>]*>.*?</\1>", " ", text)
    paragraphs = [
        _strip_tags(part)
        for part in re.findall(r"(?is)<p[^>]*>(.*?)</p>", text)
    ]
    # 去掉面包屑、字号/打印/分享等页面框架文字，只留正文段落
    skip_words = ("首页 >", "首页>", "当前位置", "您的位置", "字号", "打印本页", "分享到", "扫一扫", "关闭窗口")
    paragraphs = [
        part
        for part in paragraphs
        if len(part) >= 20 and not any(word in part for word in skip_words)
    ]
    if paragraphs:
        body = " ".join(paragraphs)
    else:
        # 正文不在 <p> 里时，从「发布时间」之后截取，并去掉打印/分享等按钮文字
        plain = _strip_tags(text)
        marker = re.search(r"发布(时间|日期)[:：]?\s*\d{4}[/\-年.]\d{1,2}[/\-月.]\d{1,2}\s*(来源[:：]\s*\S{0,30})?", plain)
        if marker:
            plain = plain[marker.end():]
        plain = re.sub(r"\[\s*(打印|关闭|字号|收藏|分享)\s*\]", " ", plain)
        body = " ".join(plain.split())
    # 去掉正文开头残留的「来源：xx 时间：2026-12-22 20:10」版式
    body = re.sub(
        r"^(?:来源[:：]\s*\S{0,20}\s*)?时间[:：]\s*\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:\s+\d{1,2}:\d{1,2})?\s*",
        "",
        body,
    )
    return _shorten(body, SNIPPET_CHARS)


NAV_WORDS = {"首页", "更多", "登录", "注册", "网站地图", "返回顶部", "下一页", "上一页", "English"}


class _LinkParser(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href")
        if not href:
            return
        if href.startswith(("javascript:", "mailto:", "#")):
            return
        self._href = urljoin(self.base_url, href)
        self._buf = []

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag.lower() != "a" or self._href is None:
            return
        text = " ".join("".join(self._buf).split())
        if len(text) >= 4 and text not in NAV_WORDS:
            self.links.append((text, self._href))
        self._href = None
        self._buf = []


def _strip_tags(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value or "")
    text = html.unescape(text)
    return " ".join(text.split())


def _shorten(text: str, limit: int) -> str:
    value = " ".join((text or "").split())
    return value if len(value) <= limit else value[:limit].rstrip() + "…"


def _norm_title(text: str) -> str:
    value = re.sub(r"[\s\u3000]+", "", text or "")
    value = re.sub(r"[，。！？、；：,.!?;:\-_—·（）()\\[\\]【】《》\"'“”‘’]", "", value)
    return value


def _merge_key(text: str) -> str:
    """兜底合并用的事件键：去掉文号与「解读/通知/公告」等版式词，避免同一文件被拆成多条。"""
    value = re.sub(r"[\s\u3000]+", "", text or "")
    value = re.sub(r"[〔\[（(【][^〕\]）)】]*[〕\]）)】]", "", value)
    value = re.sub(r"[，。！？、；：,.!?;:\-_—·《》\"'“”‘’]", "", value)
    value = re.sub(r"\d+号", "", value)
    for word in ("答记者问", "解读", "公告", "通知"):
        value = value.replace(word, "")
    return value


def _bigrams(text: str) -> set[str]:
    if len(text) < 2:
        return {text} if text else set()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _similar(a: str, b: str, threshold: float = 0.6) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    left, right = _bigrams(a), _bigrams(b)
    if not left or not right:
        return False
    return len(left & right) / len(left | right) >= threshold


def _parse_now(value=None) -> datetime:
    if value is None:
        return datetime.now().astimezone()
    if isinstance(value, datetime):
        return value.astimezone() if value.tzinfo else value.astimezone()
    text = str(value).strip()
    parsed = datetime.fromisoformat(text)
    return parsed.astimezone() if parsed.tzinfo else parsed.astimezone()


def _parse_clock(value: str) -> tuple[int, int]:
    try:
        hour, minute = str(value or "08:30").split(":")
        return int(hour), int(minute)
    except (TypeError, ValueError):
        return 8, 30


def _short_error(exc: Exception) -> str:
    text = f"{type(exc).__name__}: {exc}".strip()
    return text[:180]


# ---------- 抓取 ----------


def _parse_rss(text: str, limit: int) -> list[FetchedItem]:
    root = ElementTree.fromstring(text)
    items: list[FetchedItem] = []
    for node in root.iter("item"):
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        if not link:
            guid = (node.findtext("guid") or "").strip()
            link = guid if guid.startswith("http") else ""
        summary = _strip_tags(node.findtext("description") or "")
        if title and link:
            published, _precision = item_date(link)
            items.append(FetchedItem(title, link, summary, published.isoformat() if published else ""))
        if len(items) >= limit:
            return items
    atom_ns = "{http://www.w3.org/2005/Atom}"
    for node in root.iter(f"{atom_ns}entry"):
        title = (node.findtext(f"{atom_ns}title") or "").strip()
        link = ""
        for link_node in node.findall(f"{atom_ns}link"):
            if link_node.get("rel") in (None, "alternate"):
                link = link_node.get("href") or ""
                break
        summary = _strip_tags(node.findtext(f"{atom_ns}summary") or node.findtext(f"{atom_ns}content") or "")
        if title and link:
            published, _precision = item_date(link)
            items.append(FetchedItem(title, link, summary, published.isoformat() if published else ""))
        if len(items) >= limit:
            break
    return items


def _parse_html(text: str, base_url: str, limit: int = PARSE_LIMIT) -> list[FetchedItem]:
    parser = _LinkParser(base_url)
    parser.feed(text)
    items: list[FetchedItem] = []
    seen: set[str] = set()
    for title, link in parser.links:
        if link in seen:
            continue
        host = (urlparse(link).hostname or "").lower()
        if not host:
            continue
        seen.add(link)
        published, _precision = item_date(link)
        items.append(FetchedItem(title, link, "", published.isoformat() if published else ""))
        if len(items) >= limit:
            break
    return items


def fetch_source(source: dict, settings: dict) -> dict:
    """抓取单个来源（只请求配置里的 URL，不跟随列表页外链），并在限条前做旧稿与主题过滤。"""
    if not settings.get("network", {}).get("enabled"):
        raise RuntimeError("联网总开关已关闭")
    url = (source.get("url") or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("来源 URL 无效")
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 LocalWorkAssistant/1.0",
            "Accept-Language": "zh-CN,zh;q=0.9",
        },
    )
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:
        raw = response.read(MAX_BYTES + 1)
        charset = response.headers.get_content_charset() or ""
    if len(raw) > MAX_BYTES:
        raw = raw[:MAX_BYTES]
    text = _decode(raw, charset)
    mode = (source.get("fetch") or "html").lower()
    if mode == "rss" or text.lstrip().startswith(("<?xml", "<rss", "<feed")):
        items = _parse_rss(text, PARSE_LIMIT)
    else:
        items = _parse_html(text, url)

    intel_settings = settings.get("intel", {})
    max_age = int(intel_settings.get("max_age_days") or 0)
    rule = topic_rule(intel_settings, source.get("topic") or "finance")
    today = datetime.now().astimezone().date()
    kept: list[FetchedItem] = []
    skipped_stale = 0
    skipped_topic = 0
    for item in items:
        published, precision = item_date(item.url)
        if not is_fresh(published, precision, today, max_age):
            skipped_stale += 1
            continue
        if not topic_allowed(f"{item.title} {item.summary}", rule):
            skipped_topic += 1
            continue
        item.published = published.isoformat() if published else ""
        kept.append(item)

    # 有日期的条目优先且按日期倒序；只有当来源普遍取不到日期时，才用无日期的链接补位。
    # 这样既保留日期过滤，又避免栏目导航（如「能源独家」）混入候选。
    dated = sorted([item for item in kept if item.published], key=lambda item: item.published, reverse=True)
    undated = [item for item in kept if not item.published]
    if len(dated) >= 3:
        kept = dated[:MAX_PER_SOURCE]
    else:
        kept = (dated + undated[: MAX_PER_SOURCE - len(dated)])[:MAX_PER_SOURCE]
    return {
        "items": [
            {"title": item.title, "url": item.url, "summary": item.summary, "published": item.published}
            for item in kept
        ],
        "error": None,
        "skipped_stale": skipped_stale,
        "skipped_topic": skipped_topic,
    }


class DbStore:
    def __init__(self):
        from . import db

        self._db = db

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(row) for row in self._db.query(sql, params)]

    def execute(self, sql: str, params: tuple = ()) -> int:
        return self._db.execute(sql, params)


class IntelService:
    def __init__(
        self,
        store=None,
        *,
        settings: dict | None = None,
        logger=None,
        fetcher=None,
        model=None,
        recorder=None,
        profile_provider=None,
        context_provider=None,
        article_fetcher=None,
    ):
        self._store = store
        self._settings = settings
        self._logger = logger
        self._fetcher = fetcher
        self._model = model
        self._recorder = recorder
        self._profile_provider = profile_provider
        self._context_provider = context_provider
        self._article_fetcher = article_fetcher

    # ---------- 基础 ----------

    def settings(self) -> dict:
        return self._settings if self._settings is not None else settings_store.get_settings()

    def store(self):
        return self._store if self._store is not None else DbStore()

    def logger(self):
        if self._logger is not None:
            return self._logger
        return logging_service.log_op

    # ---------- 来源 ----------

    def sources(self) -> list[dict]:
        raw = self.settings().get("intel", {}).get("sources") or []
        result = []
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            site = str(item.get("site") or "").strip()
            if not site and url:
                site = (urlparse(url).hostname or "").strip()
            parsed = urlparse(url) if url else None
            if not url:
                state = "pending"
            elif parsed and parsed.scheme in ("http", "https") and parsed.netloc:
                state = "ready"
            else:
                state = "invalid"
            result.append(
                {
                    "id": str(item.get("id") or f"src-{index + 1}"),
                    "tier": int(item.get("tier") or 3),
                    "topic": str(item.get("topic") or "finance"),
                    "topic_label": TOPIC_LABELS.get(str(item.get("topic") or "finance"), "财经"),
                    "site": site or "未命名来源",
                    "domain": str(item.get("domain") or ""),
                    "column": str(item.get("column") or ""),
                    "url": url,
                    "fetch": str(item.get("fetch") or "html"),
                    "enabled": bool(item.get("enabled", True)),
                    "state": state,
                    "state_label": {"ready": "已配置", "pending": "待配置", "invalid": "URL 无效"}[state],
                    "tier_label": TIER_LABELS.get(int(item.get("tier") or 3), "三档"),
                }
            )
        result.sort(key=lambda item: (item["tier"], item["site"]))
        return result

    def source_summary(self) -> dict:
        sources = self.sources()
        ready = [item for item in sources if item["enabled"] and item["state"] == "ready"]
        pending = [item for item in sources if item["enabled"] and item["state"] == "pending"]
        invalid = [item for item in sources if item["enabled"] and item["state"] == "invalid"]
        disabled = [item for item in sources if not item["enabled"]]
        return {
            "total": len(sources),
            "ready": len(ready),
            "pending": len(pending),
            "invalid": len(invalid),
            "disabled": len(disabled),
            "items": sources,
        }

    # ---------- 查询 ----------

    def _batch_by_date(self, batch_date: str) -> dict | None:
        rows = self.store().query("SELECT * FROM intel_batches WHERE batch_date=?", (batch_date,))
        return self._batch_dict(rows[0]) if rows else None

    def _batch_dict(self, row) -> dict:
        data = dict(row)
        data["is_catchup"] = bool(data.get("is_catchup"))
        data["trigger_label"] = TRIGGER_LABELS.get(data.get("trigger"), data.get("trigger"))
        data["status_label"] = {
            "running": "生成中",
            "ok": "已生成",
            "empty": "无有效情报",
            "failed": "生成失败",
        }.get(data.get("status"), data.get("status"))
        return data

    def _items(self, batch_id: int) -> list[dict]:
        rows = self.store().query(
            "SELECT * FROM intel_items WHERE batch_id=? AND withdrawn=0 "
            "ORDER BY source_tier ASC, id ASC",
            (batch_id,),
        )
        result = []
        for row in rows:
            item = dict(row)
            item["links"] = _loads(item.get("links"), [])
            item["seen"] = bool(item.get("seen"))
            item["tier_label"] = TIER_LABELS.get(int(item.get("source_tier") or 3), "三档")
            item["topic"] = item.get("topic") or "finance"
            item["topic_label"] = TOPIC_LABELS.get(item["topic"], "财经")
            item["is_interpretation"] = int(item.get("source_tier") or 3) == 2
            item["is_unverified"] = int(item.get("source_tier") or 3) == 3
            item["source_tags"] = [
                "解读" if item["is_interpretation"] else "",
                "未经证实" if item["is_unverified"] else "",
            ]
            result.append(item)
        return result

    def status(self, now=None) -> dict:
        now = _parse_now(now)
        today = now.date().isoformat()
        batch = self._batch_by_date(today)
        items = self._items(batch["id"]) if batch else []
        source_info = self.source_summary()
        network = bool(self.settings().get("network", {}).get("enabled"))
        intel_cfg = self.settings().get("intel", {})
        scheduled_time = intel_cfg.get("time", "08:30")
        fetch_time = intel_cfg.get("fetch_time", "08:20")
        scheduled = self._scheduled_dt(now)
        unread = sum(1 for item in items if not item["seen"])

        notice = ""
        if not network:
            notice = "联网总开关已关闭：不会抓取外部来源，也不会发起外部模型调用。"
        elif batch:
            prefix = "补跑" if batch["is_catchup"] else "定时"
            notice = f"今日情报已生成（{prefix} · {len(items)} 条）。"
        elif source_info["ready"] == 0:
            notice = "情报来源尚未填写栏目 URL（待配置）；补全后即可抓取。"
        elif now < scheduled:
            notice = f"每日 {fetch_time} 抓取、{scheduled_time} 生成；服务需保持运行。"
        else:
            notice = f"已过 {scheduled_time} 且今日尚未生成，等待下一次调度补跑。"

        return {
            "date": today,
            "now": now.isoformat(timespec="seconds"),
            "scheduled_time": scheduled_time,
            "fetch_time": fetch_time,
            "scheduled_at": scheduled.isoformat(timespec="seconds"),
            "network_enabled": network,
            "generated": bool(batch),
            "batch": batch,
            "items": items,
            "unread": unread,
            "sources": source_info,
            "model": {
                "state": (batch or {}).get("model_state", ""),
                "label": (batch or {}).get("model_label", ""),
                "note": (batch or {}).get("model_note", ""),
                "input_tokens": int((batch or {}).get("model_input_tokens") or 0),
                "output_tokens": int((batch or {}).get("model_output_tokens") or 0),
                "cost_cny": round(float((batch or {}).get("model_cost_cny") or 0), 6),
                "duration_ms": int((batch or {}).get("model_duration_ms") or 0),
                "estimate_cny": round(float((batch or {}).get("model_estimate_cny") or 0), 6),
            },
            "notice": notice,
            "limits": {
                "min_items": MIN_ITEMS,
                "max_items": MAX_ITEMS,
                "retention_days": RETENTION_DAYS,
                "no_history": True,
            },
        }

    def today(self, now=None) -> dict:
        data = self.status(now)
        data["items"] = data["items"]
        return data

    def _scheduled_dt(self, now: datetime) -> datetime:
        hour, minute = _parse_clock(self.settings().get("intel", {}).get("time", "08:30"))
        return now.replace(hour=hour, minute=minute, second=0, microsecond=0)

    def _prefetch_dt(self, now: datetime) -> datetime:
        hour, minute = _parse_clock(self.settings().get("intel", {}).get("fetch_time", "08:20"))
        return now.replace(hour=hour, minute=minute, second=0, microsecond=0)

    # ---------- 08:20 预抓取 ----------

    def _prefetch_path(self):
        return config.DATA_DIR / "intel_prefetch.json"

    def load_prefetch(self, today: str, now: datetime) -> dict:
        """读取当日预抓取结果；过期（超过 90 分钟）或跨日则视为没有。"""
        path = self._prefetch_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            return {}
        if data.get("date") != today:
            return {}
        try:
            fetched_at = datetime.fromisoformat(str(data.get("fetched_at")))
        except ValueError:
            return {}
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.astimezone()
        if (now - fetched_at).total_seconds() > PREFETCH_MAX_AGE_MINUTES * 60:
            return {}
        sources = data.get("sources")
        return sources if isinstance(sources, dict) else {}

    def prefetch(self, now=None) -> dict:
        """每日一次预抓取：到 fetch_time 且当天未生成批次时，把候选先取回来缓存。"""
        now = _parse_now(now)
        settings = self.settings()
        if not settings.get("network", {}).get("enabled"):
            return {"status": "skipped", "reason": "network_off"}
        today = now.date().isoformat()
        if self._batch_by_date(today):
            return {"status": "exists", "reason": "already_generated", "date": today}
        due = self._prefetch_dt(now)
        if now < due:
            return {"status": "not_due", "reason": "before_fetch_time", "date": today}
        cached = self.load_prefetch(today, now)
        if cached:
            return {"status": "cached", "date": today, "sources": len(cached)}

        source_info = self.source_summary()
        ready = [item for item in source_info["items"] if item["enabled"] and item["state"] == "ready"]
        if not ready:
            return {"status": "skipped", "reason": "no_sources", "date": today}

        fetcher = self._fetcher or fetch_source
        payload: dict[str, dict] = {}
        failures = []
        item_total = 0
        for source in ready:
            try:
                result = fetcher(source, settings) or {}
                if result.get("error"):
                    raise RuntimeError(str(result["error"]))
                rows = [
                    {
                        "title": str(row.get("title") or "").strip(),
                        "url": str(row.get("url") or "").strip(),
                        "summary": str(row.get("summary") or "").strip(),
                        "published": str(row.get("published") or "").strip(),
                    }
                    for row in (result.get("items") or [])[:MAX_PER_SOURCE]
                    if str(row.get("title") or "").strip() and str(row.get("url") or "").strip()
                ]
                payload[source["id"]] = {
                    "site": source["site"],
                    "tier": source["tier"],
                    "column": source["column"],
                    "items": rows,
                }
                item_total += len(rows)
            except Exception as exc:  # noqa: BLE001 - 预抓取失败留到生成时再试
                failures.append({"site": source["site"], "error": _short_error(exc)})

        try:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            self._prefetch_path().write_text(
                json.dumps(
                    {"date": today, "fetched_at": now.isoformat(timespec="seconds"), "sources": payload},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError as exc:  # noqa: BLE001 - 缓存失败不影响生成
            return {"status": "failed", "reason": "cache_write_failed", "message": _short_error(exc)}

        self.logger()(
            "intel_fetch",
            kind=logging_service.KIND_INTEL,
            result="ok" if payload else "fail",
            summary=(
                f"情报预抓取：{len(payload)} 个来源、{item_total} 条财经候选"
                + (f"，{len(failures)} 个来源失败" if failures else "")
            ),
            detail={"date": today, "sources": len(payload), "items": item_total, "failures": failures},
        )
        return {
            "status": "ok",
            "date": today,
            "sources": len(payload),
            "items": item_total,
            "failures": failures,
        }

    def clear_prefetch(self) -> None:
        try:
            self._prefetch_path().unlink()
        except OSError:
            pass

    # ---------- 触发 ----------

    def tick(self, now=None, trigger: str = "scheduled") -> dict:
        now = _parse_now(now)
        today = now.date().isoformat()
        self.cleanup(now)

        settings = self.settings()
        if not settings.get("network", {}).get("enabled"):
            return {
                "status": "skipped",
                "reason": "network_off",
                "message": "联网总开关已关闭：未发起任何抓取或外部调用。",
                "date": today,
            }

        with _GENERATE_LOCK:
            existing = self._batch_by_date(today)
            if existing:
                return {
                    "status": "exists",
                    "reason": "already_generated",
                    "message": f"今日批次已存在（{existing['status_label']}），不重复生成，也不重复消耗模型调用。",
                    "batch": existing,
                    "date": today,
                }

            scheduled = self._scheduled_dt(now)
            if now < scheduled:
                return {
                    "status": "not_due",
                    "reason": "before_scheduled",
                    "message": f"未到今日 {scheduled.strftime('%H:%M')}，不触发。",
                    "scheduled_at": scheduled.isoformat(timespec="seconds"),
                    "date": today,
                }

            source_info = self.source_summary()
            ready = [item for item in source_info["items"] if item["enabled"] and item["state"] == "ready"]
            if not ready:
                return {
                    "status": "skipped",
                    "reason": "no_sources",
                    "message": "没有已填写 URL 的启用来源：请先在设置页补全来源，三档默认可为空。",
                    "date": today,
                    "sources": source_info,
                }

            is_catchup = trigger in ("startup", "manual") or now >= scheduled + timedelta(minutes=2)
            batch_id = self._create_batch(today, now, trigger, is_catchup, scheduled, source_info, ready)
            return self._generate(batch_id, today, now, ready, source_info, trigger, is_catchup)

    def _create_batch(self, today, now, trigger, is_catchup, scheduled, source_info, ready) -> int:
        return self.store().execute(
            "INSERT INTO intel_batches(batch_date, status, trigger, is_catchup, scheduled_for, "
            "started_at, sources_total, sources_ok, sources_failed, candidates, merged, item_count, "
            "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                today,
                "running",
                trigger,
                1 if is_catchup else 0,
                scheduled.strftime("%H:%M"),
                now.isoformat(timespec="seconds"),
                len(source_info["items"]),
                0,
                0,
                0,
                0,
                0,
                now_iso(),
            ),
        )

    def _generate(self, batch_id, today, now, ready, source_info, trigger, is_catchup) -> dict:
        settings = self.settings()
        fetched_at = now_iso()
        candidates: list[dict] = []
        failures: list[dict] = []
        sources_ok = 0
        fetcher = self._fetcher or fetch_source
        prefetched = self.load_prefetch(today, now)

        for order, source in enumerate(ready):
            cached = prefetched.get(source["id"]) if prefetched else None
            if cached is not None:
                got = self._add_candidates(candidates, cached.get("items") or [], source, order, fetched_at)
                sources_ok += 1
                self.logger()(
                    "intel_fetch",
                    kind=logging_service.KIND_INTEL,
                    result="ok",
                    summary=f"情报来源使用 {settings.get('intel', {}).get('fetch_time', '08:20')} 预抓取：{source['site']}（{got} 条候选）",
                    detail={
                        "batch_id": batch_id,
                        "date": today,
                        "source": source["site"],
                        "tier": source["tier"],
                        "url": source["url"],
                        "fetched": got,
                        "mode": "prefetch",
                    },
                )
                continue
            try:
                result = fetcher(source, settings) or {}
                if result.get("error"):
                    raise RuntimeError(str(result["error"]))
                got = self._add_candidates(
                    candidates, (result.get("items") or [])[:MAX_PER_SOURCE], source, order, fetched_at
                )
                sources_ok += 1
                self.logger()(
                    "intel_fetch",
                    kind=logging_service.KIND_INTEL,
                    result="ok",
                    summary=f"情报来源抓取成功：{source['site']}（{got} 条候选）",
                    detail={
                        "batch_id": batch_id,
                        "date": today,
                        "source": source["site"],
                        "tier": source["tier"],
                        "url": source["url"],
                        "fetched": got,
                        "skipped_stale": result.get("skipped_stale", 0),
                        "skipped_topic": result.get("skipped_topic", 0),
                    },
                )
            except Exception as exc:  # noqa: BLE001 - 单源失败不影响整批
                reason = _short_error(exc)
                failures.append(
                    {"site": source["site"], "tier": source["tier"], "url": source["url"], "error": reason}
                )
                self.logger()(
                    "intel_fetch",
                    kind=logging_service.KIND_INTEL,
                    result="fail",
                    summary=f"情报来源抓取失败：{source['site']}",
                    detail={
                        "batch_id": batch_id,
                        "date": today,
                        "source": source["site"],
                        "tier": source["tier"],
                        "url": source["url"],
                        "error": reason,
                    },
                )

        # 二次过滤：注入的抓取器或预抓取缓存也要过一遍日期与主题规则
        candidates, dropped_old, dropped_topic = self._filter_candidates(candidates, settings, now.date())
        candidates, dropped_dup = self._dedupe_candidates(candidates)
        if dropped_old or dropped_topic or dropped_dup:
            self.logger()(
                "intel_fetch",
                kind=logging_service.KIND_INTEL,
                result="ok",
                summary=(
                    f"情报候选过滤：剔除旧稿 {dropped_old} 条、主题不符 {dropped_topic} 条、重复 {dropped_dup} 条"
                ),
                detail={
                    "batch_id": batch_id,
                    "date": today,
                    "stale": dropped_old,
                    "off_topic": dropped_topic,
                    "duplicate": dropped_dup,
                },
            )

        try:
            if not candidates:
                self._finalize(
                    batch_id,
                    status="empty",
                    now=now,
                    candidates=0,
                    merged=0,
                    items=[],
                    sources_ok=sources_ok,
                    failures=failures,
                    model_state="",
                    model_label="",
                    model_note="",
                    usage={},
                )
                return self._finish_result(batch_id, today, trigger, is_catchup, failures, 0, "empty")

            seen_keys = self._recent_event_keys(now.date())
            fresh = [
                item
                for item in candidates
                if not any(_similar(_norm_title(item["title"]), key, 0.78) for key in seen_keys)
            ]
            if not fresh:
                self._finalize(
                    batch_id,
                    status="empty",
                    now=now,
                    candidates=len(candidates),
                    merged=0,
                    items=[],
                    sources_ok=sources_ok,
                    failures=failures,
                    model_state="",
                    model_label="",
                    model_note="",
                    usage={},
                )
                return self._finish_result(batch_id, today, trigger, is_catchup, failures, 0, "empty")

            # 代码只做排序与截断（能源政策 > 能源企业 > 财经；同主题按档位），不做内容层筛选
            fresh.sort(key=lambda item: (TOPIC_PRIORITY.get(item["topic"], 9), item["tier"], item["order"]))
            selected = self._enrich_snippets(fresh[:MAX_CANDIDATES])
            context = self._user_context()
            curated, model_state, model_label, model_note, usage = self._curate(selected, context)
            if not curated:
                self._finalize(
                    batch_id,
                    status="empty",
                    now=now,
                    candidates=len(candidates),
                    merged=0,
                    items=[],
                    sources_ok=sources_ok,
                    failures=failures,
                    model_state=model_state,
                    model_label=model_label,
                    model_note=model_note,
                    usage=usage,
                )
                return self._finish_result(batch_id, today, trigger, is_catchup, failures, 0, "empty")

            inserted = []
            for entry in curated:
                primary = entry["primary"]
                links = [
                    {
                        "source_name": link["source_name"],
                        "tier": link["tier"],
                        "tier_label": TIER_LABELS.get(link["tier"], "三档"),
                        "topic": link.get("topic", ""),
                        "topic_label": TOPIC_LABELS.get(link.get("topic", ""), ""),
                        "column": link.get("column", ""),
                        "url": link["url"],
                        "fetched_at": link["fetched_at"],
                    }
                    for link in entry["links"]
                ]
                item_id = self.store().execute(
                    "INSERT INTO intel_items(batch_id, title, points, advice, source_name, source_tier, "
                    "topic, source_url, fetched_at, event_key, links, seen, withdrawn, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        batch_id,
                        entry["title"],
                        entry["points"],
                        entry["advice"],
                        primary["source_name"],
                        entry["tier"],
                        entry["topic"],
                        primary["url"],
                        primary["fetched_at"],
                        entry["event_key"],
                        json.dumps(links, ensure_ascii=False),
                        0,
                        0,
                        now_iso(),
                    ),
                )
                inserted.append(item_id)

            self._finalize(
                batch_id,
                status="ok",
                now=now,
                candidates=len(candidates),
                merged=max(0, sum(len(entry["links"]) - 1 for entry in curated)),
                items=inserted,
                sources_ok=sources_ok,
                failures=failures,
                model_state=model_state,
                model_label=model_label,
                model_note=model_note,
                usage=usage,
            )
            return self._finish_result(
                batch_id, today, trigger, is_catchup, failures, len(inserted), "ok"
            )
        except Exception as exc:  # noqa: BLE001 - 批次失败需要落库并留痕
            reason = _short_error(exc)
            self.store().execute(
                "UPDATE intel_batches SET status=?, finished_at=?, failure_note=? WHERE id=?",
                ("failed", now_iso(), reason, batch_id),
            )
            self.logger()(
                "intel_fetch",
                kind=logging_service.KIND_INTEL,
                result="fail",
                summary=f"每日情报生成失败：{today}",
                detail={"batch_id": batch_id, "date": today, "error": reason},
            )
            return {
                "status": "failed",
                "reason": "generate_failed",
                "message": f"生成失败：{reason}",
                "batch_id": batch_id,
                "date": today,
            }

    def _finalize(
        self,
        batch_id,
        *,
        status,
        now,
        candidates,
        merged,
        items,
        sources_ok,
        failures,
        model_state,
        model_label,
        model_note,
        usage: dict | None = None,
    ) -> None:
        failure_note = "、".join(dict.fromkeys(item["site"] for item in failures))[:600]
        generated = now_iso()
        usage = usage or {}
        estimate = usage.get("estimate") or {}
        self.store().execute(
            "UPDATE intel_batches SET status=?, finished_at=?, generated_at=?, sources_ok=?, "
            "sources_failed=?, candidates=?, merged=?, item_count=?, model_state=?, model_label=?, "
            "model_note=?, model_input_tokens=?, model_output_tokens=?, model_cost_cny=?, "
            "model_duration_ms=?, model_estimate_cny=?, failure_note=? WHERE id=?",
            (
                status,
                generated,
                generated,
                sources_ok,
                len(failures),
                candidates,
                merged,
                len(items),
                model_state,
                model_label,
                model_note,
                int(usage.get("input_tokens") or 0),
                int(usage.get("output_tokens") or 0),
                float(usage.get("cost_cny") or 0),
                int(usage.get("duration_ms") or 0),
                float(estimate.get("cost_cny") or 0),
                failure_note,
                batch_id,
            ),
        )

    def _finish_result(self, batch_id, today, trigger, is_catchup, failures, item_count, status) -> dict:
        self.logger()(
            "intel_fetch",
            kind=logging_service.KIND_INTEL,
            result="ok" if status == "ok" else ("fail" if status == "failed" else "ok"),
            summary=(
                f"每日情报抓取：{today} · {item_count} 条"
                + (f"，{len(failures)} 个来源未取到" if failures else "")
                + ("（补跑）" if is_catchup else "")
            ),
            detail={
                "batch_id": batch_id,
                "date": today,
                "items": item_count,
                "sources_failed": len(failures),
                "failures": failures,
                "trigger": trigger,
                "is_catchup": bool(is_catchup),
            },
        )
        return {
            "status": status,
            "date": today,
            "batch_id": batch_id,
            "item_count": item_count,
            "sources_failed": len(failures),
            "failures": failures,
            "is_catchup": bool(is_catchup),
            "message": (
                f"已生成 {item_count} 条情报" + ("（补跑）" if is_catchup else "")
                if item_count
                else "今日无值得关注的信息"
            ),
        }

    # ---------- 合并 / 去重 ----------

    def _add_candidates(self, candidates, rows, source, order, fetched_at) -> int:
        got = 0
        topic = str(source.get("topic") or "finance")
        for row in rows:
            title = str(row.get("title") or "").strip()
            url = str(row.get("url") or "").strip()
            if not title or not url:
                continue
            candidates.append(
                {
                    "title": title,
                    "url": url,
                    "summary": str(row.get("summary") or "").strip(),
                    "published": str(row.get("published") or "").strip(),
                    "source_name": source["site"],
                    "source_site": source["site"],
                    "column": source["column"],
                    "tier": source["tier"],
                    "topic": topic,
                    "fetch": source["fetch"],
                    "fetched_at": fetched_at,
                    "order": order,
                }
            )
            got += 1
        return got

    def _filter_candidates(self, candidates, settings, today) -> tuple[list[dict], int, int]:
        intel_cfg = settings.get("intel", {})
        max_age = int(intel_cfg.get("max_age_days") or 0)
        kept, dropped_old, dropped_topic = [], 0, 0
        for candidate in candidates:
            published, precision = item_date(candidate["url"])
            if not is_fresh(published, precision, today, max_age):
                dropped_old += 1
                continue
            rule = topic_rule(intel_cfg, candidate.get("topic") or "finance")
            if not topic_allowed(f"{candidate['title']} {candidate.get('summary') or ''}", rule):
                dropped_topic += 1
                continue
            kept.append(candidate)
        return kept, dropped_old, dropped_topic

    def _dedupe_candidates(self, candidates: list[dict]) -> tuple[list[dict], int]:
        """URL 与标题双重去重（只做去重，不做内容筛选）。"""
        kept, seen_urls, seen_titles = [], set(), set()
        for candidate in candidates:
            url = candidate["url"]
            key = _norm_title(candidate["title"])
            if url in seen_urls or (key and key in seen_titles):
                continue
            seen_urls.add(url)
            if key:
                seen_titles.add(key)
            kept.append(candidate)
        return kept, len(candidates) - len(kept)

    def _enrich_snippets(self, candidates: list[dict]) -> list[dict]:
        """正文片段：按主题轮转抓取，避免名额被单一主题占满；最多 12 篇、单篇 6 秒超时。"""
        article_fetcher = self._article_fetcher or fetch_article_text
        buckets: dict[str, list[dict]] = {}
        for candidate in candidates:
            buckets.setdefault(candidate.get("topic") or "finance", []).append(candidate)
        ordered: list[dict] = []
        topics = sorted(buckets, key=lambda item: TOPIC_PRIORITY.get(item, 9))
        while any(buckets[topic] for topic in topics):
            for topic in topics:
                if buckets[topic]:
                    ordered.append(buckets[topic].pop(0))
        fetched = 0
        for candidate in ordered:
            if candidate.get("summary"):
                continue
            if fetched >= ARTICLE_FETCH_LIMIT:
                break
            fetched += 1
            text = article_fetcher(candidate["url"])
            if text:
                candidate["summary"] = text
        return candidates

    def _merge(self, candidates: list[dict]) -> list[dict]:
        """本地规则兜底用的事件合并：标题相似度归并，档位取最高、主题取优先级最高。"""
        groups: list[dict] = []
        for candidate in candidates:
            key = _merge_key(candidate["title"])
            matched = None
            for group in groups:
                if _similar(key, group["event_key"]):
                    matched = group
                    break
            if matched is None:
                groups.append(
                    {
                        "title": candidate["title"],
                        "event_key": key,
                        "tier": candidate["tier"],
                        "topic": candidate.get("topic") or "finance",
                        "order": candidate["order"],
                        "summary": candidate.get("summary") or "",
                        "links": [candidate],
                    }
                )
                continue
            matched["links"].append(candidate)
            matched["tier"] = min(matched["tier"], candidate["tier"])
            matched["order"] = min(matched["order"], candidate["order"])
            if TOPIC_PRIORITY.get(candidate.get("topic"), 9) < TOPIC_PRIORITY.get(matched["topic"], 9):
                matched["topic"] = candidate.get("topic") or "finance"
            if not matched["summary"] and candidate.get("summary"):
                matched["summary"] = candidate["summary"]
        return groups

    def _recent_event_keys(self, day: date_cls) -> list[str]:
        cutoff = (day - timedelta(days=RETENTION_DAYS)).isoformat()
        rows = self.store().query(
            "SELECT i.event_key FROM intel_items i "
            "JOIN intel_batches b ON b.id = i.batch_id "
            "WHERE b.batch_date >= ? AND b.batch_date < ? AND i.withdrawn=0",
            (cutoff, day.isoformat()),
        )
        return [row["event_key"] for row in rows if row.get("event_key")]

    def cleanup(self, now=None) -> int:
        now = _parse_now(now)
        cutoff = (now.date() - timedelta(days=RETENTION_DAYS)).isoformat()
        rows = self.store().query("SELECT id FROM intel_batches WHERE batch_date < ?", (cutoff,))
        removed = 0
        for row in rows:
            self.store().execute("DELETE FROM intel_items WHERE batch_id=?", (int(row["id"]),))
            self.store().execute("DELETE FROM intel_batches WHERE id=?", (int(row["id"]),))
            removed += 1
        if removed:
            self.logger()(
                "intel_cleanup",
                kind=logging_service.KIND_INTEL,
                result="ok",
                summary=f"清理超过 {RETENTION_DAYS} 天的情报批次：{removed} 个",
                detail={"removed": removed, "cutoff": cutoff},
            )
        return removed

    # ---------- 提炼 ----------

    def _user_context(self) -> dict:
        if self._context_provider is not None:
            return self._context_provider() or {}
        profile_text = ""
        if self._profile_provider is not None:
            try:
                profile_text = (self._profile_provider() or {}).get("content", "")
            except Exception:  # noqa: BLE001
                profile_text = ""
        else:
            try:
                from .profile_service import ProfileService

                profile_text = ProfileService().current("profile").get("content", "")
            except Exception:  # noqa: BLE001
                profile_text = ""
        todos = []
        try:
            rows = self.store().query(
                "SELECT name FROM todos WHERE status='active' ORDER BY created_date DESC, id DESC LIMIT 3"
            )
            todos = [row["name"] for row in rows]
        except Exception:  # noqa: BLE001
            todos = []
        keyword = ""
        in_focus = False
        for line in (profile_text or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                in_focus = "关注" in stripped
                continue
            cleaned = stripped.lstrip(">-* ").strip().strip("「」\"'")
            if not cleaned or len(cleaned) < 2 or cleaned.startswith(("依据", "这是示例")):
                continue
            if in_focus:
                keyword = cleaned.split("：")[0].split(":")[0].strip()
                if keyword:
                    break
        if not keyword:
            for line in (profile_text or "").splitlines():
                cleaned = line.strip().lstrip(">-* ").strip()
                if cleaned and len(cleaned) >= 4 and not cleaned.startswith(("依据", "这是示例", "个人工作画像")):
                    keyword = _shorten(cleaned.split("：")[0], 20)
                    break
        return {"profile_excerpt": _shorten(profile_text, 300), "keyword": keyword, "todos": todos}

    def _model_or_none(self):
        if self._model is not None:
            return self._model, "injected"
        settings = self.settings()
        network = bool(settings.get("network", {}).get("enabled"))
        models = settings.get("models", {})
        external = models.get("deepseek", {})
        local = models.get("ollama", {})
        route = settings.get("routing", {}).get("intel", "external")
        from .model_service import ModelService

        if route == "external" and network and external.get("api_key") and external.get("name"):
            return ModelService(settings=settings, recorder=self._recorder), "external"
        if local.get("name") and local.get("base_url"):
            return ModelService(settings=settings, recorder=self._recorder), "local"
        if network and external.get("api_key") and external.get("name"):
            return ModelService(settings=settings, recorder=self._recorder), "external"
        return None, ""

    def _build_prompt(self, candidates: list[dict], context: dict) -> str:
        payload = [
            {
                "index": index,
                "title": candidate["title"],
                "source": candidate["source_name"],
                "tier": candidate["tier"],
                "topic": TOPIC_LABELS.get(candidate.get("topic"), ""),
                "published": candidate.get("published") or "未知",
                "snippet": _shorten(candidate.get("summary") or "", SNIPPET_CHARS),
            }
            for index, candidate in enumerate(candidates, 1)
        ]
        return (
            f"{INTEL_INSTRUCTIONS}\n\n"
            f"【用户画像摘要】\n{context.get('profile_excerpt') or '（未设置）'}\n\n"
            f"【进行中待办】\n{'、'.join(context.get('todos') or []) or '（无）'}\n\n"
            f"【候选】\n{json.dumps(payload, ensure_ascii=False)}"
        )

    def _curate(self, candidates: list[dict], context: dict) -> tuple[list[dict], str, str, str, dict]:
        """模型层整理入口：选题、合并、提炼要点、写建议；失败时逐级降级。"""
        if not candidates:
            return [], "none", "", "", {}
        model, channel = self._model_or_none()
        if model is None:
            return (
                self._rule_curate(candidates, context),
                "mock",
                MOCK_MODEL_LABEL,
                "未配置可用的模型通道（DeepSeek / Ollama），本次为本地规则兜底，未调用模型。",
                {},
            )
        prompt = self._build_prompt(candidates, context)
        estimate = {}
        try:
            if hasattr(model, "estimate"):
                estimate = model.estimate("intel", prompt) or {}
        except Exception:  # noqa: BLE001 - 预估失败不影响主流程
            estimate = {}
        try:
            result = model.run(
                task="intel",
                messages=[
                    {"role": "system", "content": "你只输出结构化 JSON，不参与来源档位判断。"},
                    {"role": "user", "content": prompt},
                ],
                model_override=None if channel == "injected" else channel,
                acks={"allow_degrade": True},
                session_id=None,
            )
        except Exception as exc:  # noqa: BLE001 - 模型不可用回退本地规则
            note = f"模型不可用（{_short_error(exc)}），已回退本地规则兜底并标注降级原因。"
            return (
                self._rule_curate(candidates, context),
                "mock",
                MOCK_MODEL_LABEL,
                note,
                {"estimate": estimate},
            )

        parsed = _parse_intel_json(result.get("content") or "")
        entries = self._model_entries(parsed, candidates)
        if not entries:
            note = "模型返回内容不合规（JSON 解析失败或字段缺失），已回退本地规则兜底。"
            return (
                self._rule_curate(candidates, context),
                "mock",
                MOCK_MODEL_LABEL,
                note,
                {"estimate": estimate},
            )

        result_usage = result.get("usage") or {}
        usage = {
            "input_tokens": int(result_usage.get("input_tokens") or 0) or estimate_tokens(prompt),
            "output_tokens": int(result_usage.get("output_tokens") or 0)
            or estimate_tokens(result.get("content") or ""),
            "cost_cny": float(result.get("cost_cny") or 0),
            "duration_ms": int(result.get("duration_ms") or 0),
            "estimate": estimate,
        }
        label = result.get("model") or "真实模型"
        return entries, "model", label, self._usage_note(usage, len(entries)), usage

    def _usage_note(self, usage: dict, count: int) -> str:
        parts = [f"输入 {usage.get('input_tokens', 0)} / 输出 {usage.get('output_tokens', 0)} tokens"]
        parts.append(f"实际费用 ¥{float(usage.get('cost_cny') or 0):.4f}")
        estimate = usage.get("estimate") or {}
        if estimate.get("cost_cny") is not None:
            parts.append(f"调用前预估 ¥{float(estimate['cost_cny']):.4f}")
        if usage.get("duration_ms"):
            parts.append(f"耗时 {int(usage['duration_ms']) / 1000:.1f}s")
        parts.append(f"模型产出 {count} 条")
        return " · ".join(parts)

    def _model_entries(self, parsed: list[dict] | None, candidates: list[dict]) -> list[dict]:
        """校验模型输出：编号越界、缺要点/建议、重复条目的直接丢弃，不静默编造。"""
        if not parsed:
            return []
        entries: list[dict] = []
        seen_titles: set[str] = set()
        for raw in parsed:
            if not isinstance(raw, dict):
                continue
            raw_indexes = raw.get("indexes")
            if not isinstance(raw_indexes, list):
                raw_indexes = [raw.get("index")]
            indexes: list[int] = []
            for value in raw_indexes:
                try:
                    number = int(value)
                except (TypeError, ValueError):
                    continue
                if 1 <= number <= len(candidates):
                    indexes.append(number)
            indexes = list(dict.fromkeys(indexes))
            if not indexes:
                continue
            links = [candidates[number - 1] for number in indexes]
            title = str(raw.get("title") or "").strip() or links[0]["title"]
            points = str(raw.get("points") or "").strip()
            advice = str(raw.get("advice") or "").strip()
            if not points or not advice:
                continue
            key = _norm_title(title)
            if key and key in seen_titles:
                continue
            if key:
                seen_titles.add(key)
            topic = str(raw.get("topic") or "").strip()
            if topic not in TOPIC_LABELS:
                topic = min(
                    (link.get("topic") or "finance" for link in links),
                    key=lambda item: TOPIC_PRIORITY.get(item, 9),
                )
            entries.append(
                {
                    "title": _shorten(title, 120),
                    "points": _shorten(points, 160),
                    "advice": _one_sentence(_shorten(advice, 120)),
                    "topic": topic,
                    "tier": min(link["tier"] for link in links),
                    "order": min(link["order"] for link in links),
                    "links": links,
                    "primary": min(links, key=lambda link: (link["tier"], link["order"])),
                    "event_key": key,
                }
            )
        entries.sort(
            key=lambda entry: (TOPIC_PRIORITY.get(entry["topic"], 9), entry["tier"], entry["order"])
        )
        return entries[:MAX_ITEMS]

    def _rule_curate(self, candidates: list[dict], context: dict) -> list[dict]:
        """兜底：同一事件合并 + 按主题/档位排序，要点取正文首句、建议套模板。"""
        groups = self._merge(candidates)
        groups.sort(key=lambda group: (TOPIC_PRIORITY.get(group["topic"], 9), group["tier"], group["order"]))
        # 兜底也要保证结构：能源政策最多 3 条、能源企业最多 2 条，剩余由财经补位
        quota = {"energy_policy": 3, "energy_company": 2}
        picked, counts = [], {}
        for group in groups:
            topic = group["topic"]
            if topic in quota and counts.get(topic, 0) >= quota[topic]:
                continue
            picked.append(group)
            counts[topic] = counts.get(topic, 0) + 1
            if len(picked) >= MAX_ITEMS:
                break
        todo = (context.get("todos") or [""])[0]
        keyword = context.get("keyword") or ""
        entries = []
        for group in picked:
            base = group.get("summary") or group["title"]
            if todo:
                advice = f"与你正在推进的「{todo}」相关，建议今天抽时间评估影响并决定是否跟进。"
            elif keyword:
                advice = f"与你的「{keyword}」关注方向相关，建议先判断影响面再决定是否跟进。"
            else:
                advice = "建议先判断这条信息是否影响你当前的工作重点，再决定是否跟进。"
            entries.append(
                {
                    "title": group["title"],
                    "points": _shorten(base, 100),
                    "advice": _one_sentence(advice),
                    "topic": group["topic"],
                    "tier": group["tier"],
                    "order": group["order"],
                    "links": group["links"],
                    "primary": min(group["links"], key=lambda link: (link["tier"], link["order"])),
                    "event_key": group["event_key"],
                }
            )
        return entries

    # ---------- 已读与撤回 ----------

    def mark_seen(self, now=None) -> int:
        now = _parse_now(now)
        batch = self._batch_by_date(now.date().isoformat())
        if not batch:
            return 0
        rows = self.store().query(
            "SELECT COUNT(*) AS n FROM intel_items WHERE batch_id=? AND seen=0 AND withdrawn=0",
            (batch["id"],),
        )
        self.store().execute(
            "UPDATE intel_items SET seen=1 WHERE batch_id=? AND withdrawn=0", (batch["id"],)
        )
        return int(rows[0]["n"]) if rows else 0

    def withdraw(self, item_id: int, now=None) -> dict:
        now = _parse_now(now)
        rows = self.store().query(
            "SELECT i.*, b.batch_date FROM intel_items i JOIN intel_batches b ON b.id=i.batch_id WHERE i.id=?",
            (int(item_id),),
        )
        if not rows:
            raise IntelError("not_found", "情报条目不存在", 404)
        item = dict(rows[0])
        if item["batch_date"] != now.date().isoformat():
            raise IntelError("history", "v1 只支持撤下当日情报，不提供历史回看", 400)
        if item.get("withdrawn"):
            raise IntelError("already", "该条已从本地展示撤下", 400)
        self.store().execute("UPDATE intel_items SET withdrawn=1 WHERE id=?", (int(item_id),))
        self.logger()(
            "intel_withdraw",
            kind=logging_service.KIND_INTEL,
            result="ok",
            summary=f"已从本地展示撤下情报：{item['title']}（不撤销已发生的抓取）",
            detail={"item_id": int(item_id), "batch_date": item["batch_date"], "url": item["source_url"]},
        )
        return {"item_id": int(item_id), "message": "已从本地展示撤下该条（不撤销已发生的抓取）"}


def _loads(raw, default):
    try:
        value = json.loads(raw) if raw else default
    except (TypeError, json.JSONDecodeError):
        return default
    return value if isinstance(value, type(default)) else default


def _one_sentence(text: str) -> str:
    value = " ".join((text or "").replace("\n", " ").split())
    if not value:
        return ""
    if value[-1] not in "。！？!?":
        value += "。"
    return value


def _parse_intel_json(content: str) -> list[dict] | None:
    text = (content or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        return None
    cleaned = []
    for item in items:
        if not isinstance(item, dict):
            continue
        cleaned.append(item)
    return cleaned or None
