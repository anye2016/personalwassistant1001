"""设置项：默认值、校验与持久化（存本机 SQLite）。

所有默认值来自《需求说明》v0.4：端口 8787、三处目录、5 元软上限、
轻任务走本地 / 重任务走外部、情报 08:30、数据保留 30 天。
"""

import copy
import json
import re
from typing import Any
from urllib.parse import urlparse

from . import db, fsops

MASK = "••••••"
KEEP_SECRET = "__KEEP__"

# 4.2 信息源：用户拍板「只做财经 + 能源，不要时政」。
# 一档 5 条（中央会议专题 + 中央部委），二档 9 条（权威媒体财经/能源、行业媒体、企业官方要闻）。
# 全部 URL 经 2026-12-23 实际请求验证（HTTP 200、可解析、条目日期新鲜），
# 验证记录与剔除原因见 docs/情报来源候选清单-v1.md 与 docs/情报来源变更说明-财经+能源.md。
# 央视列表走 JSONP、企业官网 JS 渲染的站点不预置，也刻意不加 JSONP 能力。
INTEL_DEFAULT_SOURCES = [
    {
        "id": "gov-cn-cewc",
        "tier": 1,
        "topic": "finance",
        "site": "中国政府网",
        "domain": "www.gov.cn",
        "column": "中央经济工作会议精神专题",
        "url": "https://www.gov.cn/zhuanti/2026zyjjgzhy/index.htm",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "ce-cn-cewc",
        "tier": 1,
        "topic": "finance",
        "site": "经济日报·中国经济网",
        "domain": "www.ce.cn",
        "column": "中央经济工作会议专题",
        "url": "http://www.ce.cn/ztpd/xwzt/guonei/2026zt/jjgzh/index.shtml",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "nea-news",
        "tier": 1,
        "topic": "energy_policy",
        "site": "国家能源局",
        "domain": "www.nea.gov.cn",
        "column": "首页要闻",
        "url": "https://www.nea.gov.cn/",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "ndrc-news",
        "tier": 1,
        "topic": "energy_policy",
        "site": "国家发改委",
        "domain": "www.ndrc.gov.cn",
        "column": "新闻发布",
        "url": "https://www.ndrc.gov.cn/xwdt/xwfb/",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "ndrc-policy",
        "tier": 1,
        "topic": "energy_policy",
        "site": "国家发改委",
        "domain": "www.ndrc.gov.cn",
        "column": "政策发布·通知",
        "url": "https://www.ndrc.gov.cn/xxgk/zcfb/tz/",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "news-cn-fortune",
        "tier": 2,
        "topic": "finance",
        "site": "新华网",
        "domain": "www.news.cn",
        "column": "财经频道",
        "url": "https://www.news.cn/fortune/index.htm",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "people-cn-finance",
        "tier": 2,
        "topic": "finance",
        "site": "人民网",
        "domain": "finance.people.com.cn",
        "column": "财经频道",
        "url": "http://finance.people.com.cn/",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "ce-cn-finance",
        "tier": 2,
        "topic": "finance",
        "site": "经济日报·中国经济网",
        "domain": "finance.ce.cn",
        "column": "财经频道",
        "url": "http://finance.ce.cn/",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "news-cn-energy",
        "tier": 2,
        "topic": "energy_policy",
        "site": "新华网",
        "domain": "www.news.cn",
        "column": "能源频道",
        "url": "https://www.news.cn/energy/",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "ce-cn-energy",
        "tier": 2,
        "topic": "energy_company",
        "site": "经济日报·中国经济网",
        "domain": "www.ce.cn",
        "column": "能源频道",
        "url": "http://www.ce.cn/cysc/ny/",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "cpnn-xny",
        "tier": 2,
        "topic": "energy_company",
        "site": "中国电力报",
        "domain": "www.cpnn.com.cn",
        "column": "新能源",
        "url": "https://www.cpnn.com.cn/news/xny/",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "cpnn-nyqy",
        "tier": 2,
        "topic": "energy_company",
        "site": "中国电力报",
        "domain": "www.cpnn.com.cn",
        "column": "能源企业",
        "url": "https://www.cpnn.com.cn/news/nyqy/",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "csg-news",
        "tier": 2,
        "topic": "energy_company",
        "site": "南方电网",
        "domain": "www.csg.cn",
        "column": "公司要闻",
        "url": "https://www.csg.cn/xwzx/2026/2026gsyw/",
        "fetch": "html",
        "enabled": True,
    },
    {
        "id": "spic-news",
        "tier": 2,
        "topic": "energy_company",
        "site": "国家电投",
        "domain": "www.spic.com.cn",
        "column": "集团要闻",
        "url": "https://www.spic.com.cn/2021/xwzx/jtyw/",
        "fetch": "html",
        "enabled": True,
    },
]

# 主题：来源配置里标明主题，抓取时按主题选关键词做兜底过滤，模型层再做最终选题。
TOPIC_LABELS = {"finance": "财经", "energy_policy": "能源政策", "energy_company": "能源企业"}
TOPIC_VALUES = tuple(TOPIC_LABELS)
# 排在前面的主题优先产出（能源政策 > 能源企业 > 财经）
TOPIC_PRIORITY = {"energy_policy": 0, "energy_company": 1, "finance": 2}

# 主题关键词：先排除明确非财经/非能源话题，再要求命中本主题至少一个关键词。
# 用户可在设置页改这三组列表；这里的默认值只影响未自行保存过过滤配置的环境。
INTEL_TOPIC_INCLUDE_FINANCE = [
    "经济", "财经", "金融", "宏观", "政策", "财政", "货币", "央行", "利率", "汇率",
    "人民币", "美元", "指数", "股市", "股票", "A股", "港股", "债市", "债券", "基金",
    "保险", "银行", "券商", "上市", "融资", "投资", "消费", "外贸", "进出口", "出口",
    "进口", "贸易", "关税", "产业", "制造业", "企业", "公司", "营收", "利润", "物价",
    "通胀", "CPI", "PPI", "GDP", "就业", "收入", "房地产", "楼市", "土地",
    "黄金", "期货", "市场", "订单", "供应链", "产能", "降准", "降息", "加息",
    "信贷", "贷款", "预算", "税", "补贴", "营商环境", "民营", "中小微", "市值", "分红",
    "并购", "重组", "出海", "零售", "业绩",
]
INTEL_TOPIC_INCLUDE_ENERGY = [
    "能源", "电力", "电网", "电价", "发电", "光伏", "风电", "储能", "电池", "锂电",
    "氢能", "核电", "水电", "火电", "煤炭", "煤电", "石油", "原油", "天然气", "液化天然气",
    "油气", "油田", "气田", "炼化", "管道", "加油站", "充电桩", "新能源", "可再生能源",
    "装机", "机组", "变电站", "特高压", "输电", "配电", "碳达峰", "碳中和", "双碳",
    "硅料", "组件", "逆变器", "新能源汽车", "车企", "中石油", "中石化", "中海油",
    "国家电网", "南方电网", "国家能源集团", "华能", "大唐", "华电", "国家电投",
    "宁德时代", "隆基", "阳光电源", "比亚迪", "风光", "绿电", "电力市场",
]
INTEL_TOPIC_EXCLUDE = [
    "足球", "篮球", "排球", "奥运", "亚运", "全运会", "赛事", "球员", "球队", "明星",
    "综艺", "电影", "电视剧", "演唱会", "票房", "天气", "气温", "台风", "暴雨", "寒潮",
    "地震", "洪水", "火灾", "车祸", "军事", "军演", "演习", "武器", "导弹", "战争",
    "反腐", "违纪", "落马", "判刑", "案件", "庭审", "高考", "考研", "开学", "校园",
    "疫苗", "医院", "健康", "旅游", "景区", "美食", "彩票",
    "会见", "出访", "外交", "大使", "军委", "阅兵", "人事任免", "干部公示",
]

DEFAULTS: dict[str, Any] = {
    "work_dir": "",
    "dirs": {
        "todo": "待办",
        "output": "输出",
        "completed": "已完成",
    },
    "context_injection": True,
    "network": {"enabled": True},
    "daily_cap": {"enabled": True, "cny": 5.0},
    "models": {
        "ollama": {"base_url": "http://127.0.0.1:11434", "name": ""},
        "deepseek": {"base_url": "https://api.deepseek.com", "name": "deepseek-chat", "api_key": ""},
        "mock": {"enabled": True},
        "timeout_seconds": 60.0,
    },
    "routing": {
        "classify": "local",
        "summarize": "local",
        "todo_extract": "local",
        "write_doc": "external",
        "ideate": "external",
        "intel": "external",
    },
    "prices": {
        "currency": "CNY",
        "deepseek_input_per_mtok": 2.0,
        "deepseek_output_per_mtok": 8.0,
        "note": "默认单价仅供演示，请按官方价格在设置中维护",
    },
    "scan": {
        "exclude_dirs": [".git", "node_modules", "$RECYCLE.BIN", ".Trash", ".venv"],
        "exclude_exts": [".tmp"],
        "max_file_mb": 20,
        "batch_size": 25,
        "use_model": False,
    },
    "intel": {
        "time": "08:30",
        "fetch_time": "08:20",
        "max_age_days": 7,
        "topic_filter": {
            "enabled": True,
            "exclude": list(INTEL_TOPIC_EXCLUDE),
            "topics": {
                "finance": list(INTEL_TOPIC_INCLUDE_FINANCE),
                "energy": list(INTEL_TOPIC_INCLUDE_ENERGY),
            },
        },
        "retention_days": 30,
        "sources": copy.deepcopy(INTEL_DEFAULT_SOURCES),
        "sources_configured": False,
        "custom_sources": [],
    },
    "ui": {"intel_collapsed": True},
}

ROUTE_TASKS = {
    "classify": "文件归类",
    "summarize": "摘要",
    "todo_extract": "待办识别",
    "write_doc": "写文档",
    "ideate": "出主意",
    "intel": "情报提炼",
}

ROUTE_VALUES = {"local", "external"}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class SettingsError(ValueError):
    pass


def _deep_merge(base: dict, override: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _load_raw() -> dict:
    rows = db.query("SELECT key, value FROM settings")
    stored = {}
    for row in rows:
        try:
            stored[row["key"]] = json.loads(row["value"])
        except json.JSONDecodeError:
            continue
    merged = _deep_merge(DEFAULTS, stored)
    # 用户从未保存过来源（sources_configured 为假）时，始终回落到当前版本的预置来源，
    # 避免旧版本留下的空 URL 条目挡住 1.0.1 起的财经 + 能源来源预置。
    if not merged["intel"].get("sources_configured"):
        merged["intel"]["sources"] = copy.deepcopy(INTEL_DEFAULT_SOURCES)
    # retention_days 固定 30 天，不允许改小成大
    merged["intel"]["retention_days"] = DEFAULTS["intel"]["retention_days"]
    return merged


def _save_group(key: str, value: Any) -> None:
    db.execute(
        "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, json.dumps(value, ensure_ascii=False), db.now_iso()),
    )


def get_settings() -> dict:
    return _load_raw()


def set_work_dir(path: str) -> None:
    value = _require_str(path, "工作目录", 1000)
    if not value:
        raise SettingsError("工作目录不能为空")
    _save_group("work_dir", value)


def public_settings() -> dict:
    s = _load_raw()
    key = s["models"]["deepseek"].get("api_key") or ""
    s["models"]["deepseek"]["api_key"] = MASK if key else ""
    s["models"]["deepseek"]["has_api_key"] = bool(key)
    s["resolved_dirs"] = {
        name: (str(path) if path else "") for name, path in fsops.resolve_dirs(s).items()
    }
    return s


def _require_str(value: Any, label: str, max_len: int = 500) -> str:
    if not isinstance(value, str):
        raise SettingsError(f"{label} 需为文本")
    value = value.strip()
    if len(value) > max_len:
        raise SettingsError(f"{label} 过长（最多 {max_len} 字符）")
    return value


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise SettingsError(f"{label} 需为开关值")
    return value


def _require_url(value: Any, label: str) -> str:
    url = _require_str(value, label)
    if not re.match(r"^https?://", url):
        raise SettingsError(f"{label} 需为 http:// 或 https:// 开头的地址")
    return url.rstrip("/")


def _require_number(value: Any, label: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(f"{label} 需为数字")
    if not (lo <= float(value) <= hi):
        raise SettingsError(f"{label} 需在 {lo} ~ {hi} 之间")
    return float(value)


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _normalize_sources(value: Any) -> list[dict]:
    """校验并规范化情报来源列表：档位只来自配置，URL 可为空（待配置）。"""
    if not isinstance(value, list):
        raise SettingsError("情报来源需为列表")
    result: list[dict] = []
    for index, item in enumerate(value[:50]):
        if not isinstance(item, dict):
            raise SettingsError("每条情报来源需为对象")
        tier = item.get("tier", 3)
        if isinstance(tier, bool) or not isinstance(tier, (int, float)) or int(tier) not in (1, 2, 3):
            raise SettingsError("情报来源档位只能是 1 / 2 / 3")
        site = _require_str(item.get("site", ""), "来源站点", 60)
        column = _require_str(item.get("column", ""), "来源栏目", 120)
        url = _require_str(item.get("url", ""), "来源 URL", 2000)
        if url:
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise SettingsError("来源 URL 需为 http:// 或 https:// 开头的地址")
        fetch = str(item.get("fetch") or "html").strip().lower()
        if fetch not in ("html", "rss"):
            raise SettingsError("抓取方式只能是 html 或 rss")
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise SettingsError("来源启用状态需为开关值")
        source_id = _require_str(item.get("id", ""), "来源标识", 60) or f"src-{index + 1}"
        domain = _require_str(item.get("domain", ""), "来源域名", 120)
        topic = str(item.get("topic") or "finance").strip().lower()
        if topic not in TOPIC_VALUES:
            raise SettingsError("来源主题只能是 finance / energy_policy / energy_company")
        result.append(
            {
                "id": source_id,
                "tier": int(tier),
                "topic": topic,
                "site": site,
                "domain": domain,
                "column": column,
                "url": url,
                "fetch": fetch,
                "enabled": enabled,
            }
        )
    return result


def patch(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise SettingsError("设置内容格式不正确")
    if "work_dir" in payload:
        raise SettingsError("工作目录请通过「工作目录」页面设置")

    current = _load_raw()
    updated = copy.deepcopy(current)
    errors: list[str] = []

    def safe(fn, *args):
        try:
            return fn(*args)
        except SettingsError as exc:
            errors.append(str(exc))
            return None

    dirs = payload.get("dirs")
    if dirs is not None:
        if not isinstance(dirs, dict):
            raise SettingsError("目录设置格式不正确")
        for name, label in (("todo", "待办目录"), ("output", "输出目录"), ("completed", "「已完成」目录")):
            if name in dirs:
                value = _require_str(dirs[name], label, 300)
                if not value:
                    raise SettingsError(f"{label} 不能为空")
                updated["dirs"][name] = value

    if "context_injection" in payload:
        updated["context_injection"] = _require_bool(payload["context_injection"], "上下文注入开关")

    network = payload.get("network")
    if isinstance(network, dict) and "enabled" in network:
        updated["network"]["enabled"] = _require_bool(network["enabled"], "联网总开关")

    cap = payload.get("daily_cap")
    if isinstance(cap, dict):
        if "enabled" in cap:
            updated["daily_cap"]["enabled"] = _require_bool(cap["enabled"], "单日软上限开关")
        if "cny" in cap:
            updated["daily_cap"]["cny"] = _require_number(cap["cny"], "单日软上限金额", 0.0, 10000.0)

    models = payload.get("models")
    if isinstance(models, dict):
        if "timeout_seconds" in models:
            updated["models"]["timeout_seconds"] = _require_number(
                models["timeout_seconds"], "模型调用超时（秒）", 5.0, 300.0
            )
        ollama = models.get("ollama")
        if isinstance(ollama, dict):
            if "base_url" in ollama:
                url = _require_url(ollama["base_url"], "Ollama 地址")
                if not _is_loopback_url(url):
                    raise SettingsError("Ollama 是本地通道，地址必须是本机回环（127.0.0.1 / localhost）")
                updated["models"]["ollama"]["base_url"] = url
            if "name" in ollama:
                updated["models"]["ollama"]["name"] = _require_str(ollama["name"], "Ollama 模型名", 120)
        deepseek = models.get("deepseek")
        if isinstance(deepseek, dict):
            if "base_url" in deepseek:
                updated["models"]["deepseek"]["base_url"] = _require_url(deepseek["base_url"], "DeepSeek 地址")
            if "name" in deepseek:
                updated["models"]["deepseek"]["name"] = _require_str(deepseek["name"], "DeepSeek 模型名", 120)
            if "api_key" in deepseek:
                raw = deepseek["api_key"]
                if raw == MASK or raw == KEEP_SECRET:
                    pass
                elif isinstance(raw, str):
                    updated["models"]["deepseek"]["api_key"] = raw.strip()
                else:
                    raise SettingsError("DeepSeek 密钥格式不正确")
        mock = models.get("mock")
        if isinstance(mock, dict) and "enabled" in mock:
            updated["models"]["mock"]["enabled"] = _require_bool(mock["enabled"], "模拟通道开关")

    routing = payload.get("routing")
    if isinstance(routing, dict):
        for task, value in routing.items():
            if task not in ROUTE_TASKS:
                continue
            if value not in ROUTE_VALUES:
                raise SettingsError(f"「{ROUTE_TASKS[task]}」的通道只能是 local 或 external")
            updated["routing"][task] = value

    prices = payload.get("prices")
    if isinstance(prices, dict):
        for field, label in (
            ("deepseek_input_per_mtok", "DeepSeek 输入单价"),
            ("deepseek_output_per_mtok", "DeepSeek 输出单价"),
        ):
            if field in prices:
                updated["prices"][field] = _require_number(prices[field], label, 0.0, 100000.0)

    scan = payload.get("scan")
    if isinstance(scan, dict):
        if "exclude_dirs" in scan:
            value = scan["exclude_dirs"]
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise SettingsError("排除目录需为列表")
            updated["scan"]["exclude_dirs"] = [v.strip() for v in value if v.strip()][:50]
        if "exclude_exts" in scan:
            value = scan["exclude_exts"]
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise SettingsError("排除后缀需为列表")
            exts = []
            for item in value:
                item = item.strip().lower()
                if not item:
                    continue
                exts.append(item if item.startswith(".") else f".{item}")
            updated["scan"]["exclude_exts"] = exts[:50]
        if "max_file_mb" in scan:
            updated["scan"]["max_file_mb"] = _require_number(scan["max_file_mb"], "单文件大小上限", 1.0, 500.0)
        if "batch_size" in scan:
            updated["scan"]["batch_size"] = int(
                _require_number(scan["batch_size"], "每批处理数量", 5.0, 200.0)
            )
        if "use_model" in scan:
            updated["scan"]["use_model"] = _require_bool(scan["use_model"], "模型增强归类开关")

    intel = payload.get("intel")
    if isinstance(intel, dict):
        if "time" in intel:
            value = _require_str(intel["time"], "情报触发时间", 5)
            if not TIME_RE.match(value):
                raise SettingsError("情报触发时间格式需为 HH:MM（24 小时制）")
            updated["intel"]["time"] = value
        if "fetch_time" in intel:
            value = _require_str(intel["fetch_time"], "情报抓取时间", 5)
            if not TIME_RE.match(value):
                raise SettingsError("情报抓取时间格式需为 HH:MM（24 小时制）")
            updated["intel"]["fetch_time"] = value
        if "max_age_days" in intel:
            updated["intel"]["max_age_days"] = int(
                _require_number(intel["max_age_days"], "旧稿过滤天数", 0.0, 30.0)
            )
        if "sources" in intel:
            updated["intel"]["sources"] = _normalize_sources(intel["sources"])
            updated["intel"]["sources_configured"] = True
        topic = intel.get("topic_filter")
        if isinstance(topic, dict):
            filter_cfg = updated["intel"]["topic_filter"]
            if "enabled" in topic:
                filter_cfg["enabled"] = _require_bool(topic["enabled"], "主题过滤开关")
            if "exclude" in topic:
                value = topic["exclude"]
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    raise SettingsError("排除词需为列表")
                filter_cfg["exclude"] = [v.strip() for v in value if v.strip()][:200]
            topics = topic.get("topics")
            if isinstance(topics, dict):
                for key, label in (("finance", "财经关键词"), ("energy", "能源关键词")):
                    if key not in topics:
                        continue
                    value = topics[key]
                    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                        raise SettingsError(f"{label}需为列表")
                    filter_cfg.setdefault("topics", {})[key] = [
                        v.strip() for v in value if v.strip()
                    ][:200]
            # 兼容旧版单一 include 字段（不再推荐，仍接受写入 finance 组）
            if "include" in topic and not isinstance(topics, dict):
                value = topic["include"]
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    raise SettingsError("主题关键词需为列表")
                filter_cfg.setdefault("topics", {})["finance"] = [
                    v.strip() for v in value if v.strip()
                ][:200]

    ui = payload.get("ui")
    if isinstance(ui, dict) and "intel_collapsed" in ui:
        updated["ui"]["intel_collapsed"] = _require_bool(ui["intel_collapsed"], "情报栏折叠状态")

    if errors:
        raise SettingsError("；".join(dict.fromkeys(errors)))

    for key in ("dirs", "context_injection", "network", "daily_cap", "models", "routing", "prices", "scan", "intel", "ui"):
        if key in payload:
            _save_group(key, updated[key])
    return public_settings()
