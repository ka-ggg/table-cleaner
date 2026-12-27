#!/usr/bin/env python3
"""只读校验 docs/index.html 的文案、SEO 结构与仓库事实是否一致。

只用标准库，不联网、不改文件。用法（从仓库根目录）：

    python3 scripts/check_landing.py

退出码 0 表示全部通过，1 表示有检查失败。
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE_PATH = ROOT / "docs" / "index.html"
README = ROOT / "README.md"
CHANGELOG = ROOT / "CHANGELOG.md"
PYPROJECT = ROOT / "pyproject.toml"
CLEANING_INIT = ROOT / "cleaning" / "__init__.py"
LIMITS = ROOT / "cleaning" / "limits.py"
APP = ROOT / "app.py"
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"

CANONICAL = "https://ka-ggg.github.io/table-cleaner/"
WATERMARK_CARD_URL = (
    "https://ka-ggg.github.io/image-watermark/?utm_source=table-cleaner&utm_medium=landing&utm_campaign=micro-tools"
)
WATERMARK_FOOTER_URL = (
    "https://ka-ggg.github.io/image-watermark/?utm_source=table-cleaner&utm_medium=footer&utm_campaign=micro-tools"
)
REQUIRED_IMAGES = {"images/logo.png", "images/hero.png", "images/shot-sample.png"}

_BLOCK_TAGS = {
    "address",
    "article",
    "aside",
    "blockquote",
    "br",
    "caption",
    "dd",
    "div",
    "dl",
    "dt",
    "figcaption",
    "figure",
    "footer",
    "h1",
    "h2",
    "h3",
    "h4",
    "header",
    "hr",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "section",
    "table",
    "td",
    "th",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "ul",
}


class PageCollector(HTMLParser):
    """收集校验需要的结构化信息，不执行脚本。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: list[dict[str, str]] = []
        self.links: list[dict[str, str]] = []
        self.external_scripts: list[dict[str, str]] = []
        self.ld_scripts: list[str] = []
        self.inline_scripts: list[str] = []
        self.imgs: list[dict[str, str]] = []
        self.anchors: list[dict[str, str]] = []
        self.navs: list[dict[str, str]] = []
        self.ids: set[str] = set()
        self.tables: list[dict[str, object]] = []
        self.title = ""
        self._in_title = False
        self._title_buf: list[str] = []
        self._visible: list[str] = []
        self._script_attrs: dict[str, str] | None = None
        self._script_buf: list[str] = []
        self._hidden_depth = 0
        self._table_stack: list[dict[str, object]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {key.lower(): (value or "") for key, value in attrs}
        if "id" in a:
            self.ids.add(a["id"])
        if tag == "meta":
            self.meta.append(a)
        elif tag == "link":
            self.links.append(a)
        elif tag == "script":
            self._script_attrs = a
            self._script_buf = []
            self._hidden_depth += 1
        elif tag == "style":
            self._hidden_depth += 1
        elif tag == "img":
            self.imgs.append(a)
        elif tag == "a":
            self.anchors.append(a)
        elif tag == "nav":
            self.navs.append(a)
        elif tag == "title":
            self._in_title = True
            self._title_buf = []
        elif tag == "table":
            table: dict[str, object] = {
                "caption": "",
                "in_caption": False,
                "th": 0,
                "th_no_scope": 0,
            }
            self._table_stack.append(table)
            self.tables.append(table)
        elif tag == "caption" and self._table_stack:
            self._table_stack[-1]["caption"] = ""
            self._table_stack[-1]["in_caption"] = True
        elif tag == "th" and self._table_stack:
            table = self._table_stack[-1]
            table["th"] = int(table["th"]) + 1
            if not a.get("scope"):
                table["th_no_scope"] = int(table["th_no_scope"]) + 1
        if tag in _BLOCK_TAGS:
            self._visible.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            attrs = self._script_attrs or {}
            text = "".join(self._script_buf).strip()
            if attrs.get("src"):
                self.external_scripts.append(attrs)
            elif "ld+json" in attrs.get("type", ""):
                self.ld_scripts.append(text)
            else:
                self.inline_scripts.append(text)
            self._script_attrs = None
            self._script_buf = []
            self._hidden_depth = max(0, self._hidden_depth - 1)
        elif tag == "style":
            self._hidden_depth = max(0, self._hidden_depth - 1)
        elif tag == "title":
            self._in_title = False
        elif tag == "caption" and self._table_stack:
            self._table_stack[-1]["in_caption"] = False
        elif tag == "table" and self._table_stack:
            self._table_stack.pop()
        if tag in _BLOCK_TAGS:
            self._visible.append(" ")

    def handle_data(self, data: str) -> None:
        if self._script_attrs is not None:
            self._script_buf.append(data)
            return
        if self._hidden_depth == 0:
            if self._in_title:
                self._title_buf.append(data)
            self._visible.append(data)
            if self._table_stack and self._table_stack[-1]["in_caption"]:
                caption = str(self._table_stack[-1]["caption"])
                self._table_stack[-1]["caption"] = caption + data

    @property
    def title_text(self) -> str:
        return re.sub(r"\s+", " ", "".join(self._title_buf)).strip()


def _meta(page: PageCollector, key: str) -> str:
    wanted = key.lower()
    for meta in page.meta:
        if meta.get("name", "").lower() == wanted or meta.get("property", "").lower() == wanted:
            return meta.get("content", "")
    return ""


def _plain(fragment: str) -> str:
    text = unescape(re.sub(r"<[^>]+>", "", fragment))
    return re.sub(r"\s+", " ", text).strip()


def _section(html: str, section_id: str) -> str:
    match = re.search(
        rf'<section\b[^>]*\bid="{re.escape(section_id)}"[^>]*>(.*?)</section>',
        html,
        re.S,
    )
    return match.group(1) if match else ""


def _footer(html: str) -> str:
    match = re.search(r"<footer\b[^>]*>(.*?)</footer>", html, re.S)
    return match.group(1) if match else ""


def _faq_pairs(html: str) -> list[tuple[str, str]]:
    match = re.search(r'<div class="faq">(.*?)</div>', html, re.S)
    if not match:
        return []
    return [
        (_plain(question), _plain(answer))
        for question, answer in re.findall(r"<h3>(.*?)</h3>\s*<p>(.*?)</p>", match.group(1), re.S)
    ]


def _ld_nodes(scripts: list[str]) -> tuple[list[dict[str, object]], list[str]]:
    nodes: list[dict[str, object]] = []
    errors: list[str] = []
    for raw in scripts:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            errors.append(str(exc))
            continue
        candidates: list[object]
        if isinstance(data, dict) and "@graph" in data:
            graph = data["@graph"]
            candidates = graph if isinstance(graph, list) else [graph]
        elif isinstance(data, list):
            candidates = data
        else:
            candidates = [data]
        for candidate in candidates:
            if isinstance(candidate, dict):
                nodes.append(candidate)
    return nodes, errors


def _type_is(node: dict[str, object], wanted: str) -> bool:
    node_type = node.get("@type")
    if isinstance(node_type, list):
        return wanted in node_type
    return node_type == wanted


def _limit_defaults(limits_text: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for key in ("ROWS", "COLS", "CELLS"):
        match = re.search(rf'TABLE_CLEANER_MAX_{key}",\s*([\d_]+)', limits_text)
        if match:
            values[key] = int(match.group(1).replace("_", ""))
    return values


def _human_wan(value: int) -> str:
    if value % 10_000 == 0:
        return f"{value // 10_000} 万"
    return f"{value}"


def main() -> int:
    failures: list[tuple[str, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        if not condition:
            failures.append((name, detail))

    if not PAGE_PATH.is_file():
        print(f"缺少页面：{PAGE_PATH}")
        return 1

    html = PAGE_PATH.read_text(encoding="utf-8")
    readme = README.read_text(encoding="utf-8")
    changelog = CHANGELOG.read_text(encoding="utf-8")
    workflow = WORKFLOW.read_text(encoding="utf-8")
    limits_text = LIMITS.read_text(encoding="utf-8")
    app_text = APP.read_text(encoding="utf-8")

    page = PageCollector()
    page.feed(html)
    page.close()
    text = re.sub(r"\s+", " ", "".join(page._visible)).strip()
    lowered = text.lower()

    canonical_links = [
        link.get("href", "") for link in page.links if "canonical" in link.get("rel", "").lower().split()
    ]

    # --- SEO / 社交卡片 -------------------------------------------------
    check("canonical 链接", canonical_links == [CANONICAL], repr(canonical_links))
    check("og:url", _meta(page, "og:url") == CANONICAL, _meta(page, "og:url"))
    check("og:type=website", _meta(page, "og:type") == "website", _meta(page, "og:type"))
    check("og:site_name", bool(_meta(page, "og:site_name")), "为空")
    check("og:title", bool(_meta(page, "og:title")), "为空")
    check("twitter:card", bool(_meta(page, "twitter:card")), "为空")
    check("theme-color", bool(_meta(page, "theme-color")), "为空")
    description = _meta(page, "description")
    check("meta description", bool(description), "为空")
    for label in ("description", "og:description", "twitter:description"):
        value = _meta(page, label)
        check(
            f"{label} 如实说明上传",
            bool(value) and "服务器" in value and "上传" in value and "不上传" not in value,
            value,
        )

    # --- JSON-LD --------------------------------------------------------
    nodes, json_errors = _ld_nodes(page.ld_scripts)
    check("JSON-LD 可解析", bool(page.ld_scripts) and not json_errors, "; ".join(json_errors))
    software = next((node for node in nodes if _type_is(node, "SoftwareApplication")), None)
    faq_node = next((node for node in nodes if _type_is(node, "FAQPage")), None)
    check("JSON-LD SoftwareApplication", software is not None)
    check("JSON-LD FAQPage", faq_node is not None)
    if software is not None:
        check(
            "SoftwareApplication.name", "table-cleaner" in str(software.get("name", "")), str(software.get("name", ""))
        )
        check("SoftwareApplication.url", software.get("url") == CANONICAL, str(software.get("url", "")))
        offers = software.get("offers")
        check(
            "SoftwareApplication 免费",
            isinstance(offers, dict) and str(offers.get("price")) == "0",
            str(offers),
        )
    page_faq = _faq_pairs(html)
    if faq_node is not None:
        entities = faq_node.get("mainEntity", [])
        json_faq: list[tuple[str, str]] = []
        if isinstance(entities, list):
            for entity in entities:
                if not isinstance(entity, dict):
                    continue
                answer = entity.get("acceptedAnswer", {})
                answer_text = answer.get("text", "") if isinstance(answer, dict) else ""
                json_faq.append((str(entity.get("name", "")), str(answer_text)))
        check(
            "FAQPage 与页内 FAQ 一致",
            json_faq == page_faq,
            f"JSON {len(json_faq)} 条 / 页面 {len(page_faq)} 条",
        )
    check("JSON-LD 未出现「不上传」", "不上传" not in json.dumps(nodes, ensure_ascii=False))

    # --- 同系列工具矩阵 --------------------------------------------------
    tools_html = _section(html, "tools")
    tools_links = [unescape(href) for href in re.findall(r'href="([^"]+)"', tools_html)]
    tools_cards = re.findall(r'<div class="card">', tools_html)
    check("「五个小工具」文案", "五个小工具" in text)
    check("「其余四个」文案", "其余四个" in text)
    check("不残留「四个小工具」", "四个小工具" not in text)
    check("不残留「其余三个 / 另外三个工具」", "其余三个" not in text and "另外三个工具" not in text)
    check("同系列他工具卡片数量=4", len(tools_cards) == 4, f"实际 {len(tools_cards)}")
    check("工具页板块存在", bool(tools_html))
    check("水印卡片链接", WATERMARK_CARD_URL in tools_links, str(tools_links))
    check(
        "水印卡片简介",
        "文字/Logo/平铺批量加水印" in text and "纯前端不上传" in text,
    )
    card_links = [href for href in tools_links if "ka-ggg.github.io/" in href]
    check(
        "四张卡片均带矩阵 UTM",
        len(card_links) == 4
        and all(
            "utm_source=table-cleaner" in href and "utm_medium=landing" in href and "utm_campaign=micro-tools" in href
            for href in card_links
        ),
        str(card_links),
    )
    footer_html = _footer(html)
    footer_links = [unescape(href) for href in re.findall(r'href="([^"]+)"', footer_html)]
    check("页脚微工具链接", "同系列微工具" in _plain(footer_html))
    check("页脚水印 UTM 链接", WATERMARK_FOOTER_URL in footer_links, str(footer_links))

    # --- 隐私与服务端上传 -------------------------------------------------
    check("隐私段写作「另外四个工具」", "同系列另外四个工具" in text)
    check("隐私段列出图片加水印", "图片加水印" in text)
    check("明确提到上传到服务器", "上传到服务器" in text or "上传到托管服务器" in text)
    for phrase in ("内存", "不落盘", "会话结束", "本地运行", "Streamlit", "云端", "试用", "机密"):
        check(f"隐私措辞包含「{phrase}」", phrase in text)
    self_no_upload = re.search(r"(在线版|table-cleaner|本工具)[^。！？]{0,30}不上传", text, re.IGNORECASE)
    check(
        "未把本工具（在线版）说成不上传",
        self_no_upload is None,
        self_no_upload.group(0) if self_no_upload else "",
    )

    # --- 未证实的竞品与禁写词 --------------------------------------------
    check("不出现 CleanCSV Pro", "cleancsv" not in lowered)
    check("不出现未证实付费竞品断言", "常放在付费版" not in text)
    check("不出现「多数同类在线工具」概括", "多数同类在线工具" not in text)
    check("不出现「多数是纯前端的」概括", "多数是纯前端的" not in text)
    for banned in ("一次过审", "保证通过", "包过审", "官方认可"):
        check(f"不出现「{banned}」", banned not in text)

    # --- Dify 插件状态 ---------------------------------------------------
    check(
        "Dify 插件 PR 链接",
        any("langgenius/dify-plugins/pull/4519" in link for link in [a.get("href", "") for a in page.anchors]),
    )
    check("Dify 状态：还没合并", "还没合并" in text)
    check("Dify 状态：还没上架", "还没上架" in text)
    check("不写「已提交官方 Marketplace 审核」", "Marketplace 审核" not in text)
    check("竞品/对标有出处", all(name in text for name in ("OpenRefine", "Trifacta", "Power Query")))
    check("对标来源带核查日期", "2026-12-25" in text)
    source_links = [unescape(href) for href in re.findall(r'href="([^"]+)"', html)]
    check(
        "对标来源链接",
        any("nosheet.ai" in link for link in source_links)
        and any("thinkingai.cn" in link for link in source_links)
        and any("openrefine.org" in link for link in source_links),
    )

    # --- 版本与数字 -------------------------------------------------------
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    version = pyproject["project"]["version"]
    official = re.search(r'__version__\s*=\s*"([^"]+)"', CLEANING_INIT.read_text(encoding="utf-8"))
    changelog_version = re.search(r"^## \[(\d+\.\d+\.\d+)\] — ", changelog, re.MULTILINE)
    check("版本：pyproject", bool(version))
    check("版本：cleaning.__version__ 一致", official is not None and official.group(1) == version)
    check(
        "版本：CHANGELOG 最新正式版一致",
        changelog_version is not None and changelog_version.group(1) == version,
    )
    check("页脚版本对齐 pyproject", f"v{version}" in text, f"pyproject={version}")
    if software is not None:
        check(
            "JSON-LD 版本对齐 pyproject",
            software.get("softwareVersion") == version,
            str(software.get("softwareVersion", "")),
        )

    check("已删除过期的「674 项自动化测试」", "674" not in html)
    check("没有未经核验的精确测试数", re.search(r"\d+\s*项自动化测试", html) is None)
    check("mypy 0 声明", "0 mypy 类型错误" in text, "页面缺 0 mypy 类型错误")
    check("mypy CI 门禁", re.search(r"^  mypy:\s*$", workflow, re.MULTILINE) is not None and "run: mypy" in workflow)
    check("0.2s / 5 万行声明", "0.2s" in text and "5 万行" in text)
    check(
        "性能数字有仓库依据",
        "50,000 行" in readme and "**0.2**" in readme and "0.19 s" in changelog,
    )
    defaults = _limit_defaults(limits_text)
    check("上限常量存在", set(defaults) == {"ROWS", "COLS", "CELLS"}, str(defaults))
    if set(defaults) == {"ROWS", "COLS", "CELLS"}:
        check("行数上限一致", f"{_human_wan(defaults['ROWS'])}行" in text, str(defaults["ROWS"]))
        check("列数上限一致", f"{defaults['COLS']} 列" in text, str(defaults["COLS"]))
        check("单元格上限一致", f"{_human_wan(defaults['CELLS'])}单元格" in text, str(defaults["CELLS"]))
    step_labels = re.findall(r'st\.subheader\("[1-8]\. ', app_text)
    check("应用确有 8 步", len(step_labels) == 8, f"实际 {len(step_labels)}")
    check("页面写「8 步向导」", "8 步向导" in text)
    check("不再写「四步走完」", "四步走完" not in text)

    # --- 图片与无障碍 -----------------------------------------------------
    check("页面标题", bool(page.title_text), "为空")
    for image in page.imgs:
        src = image.get("src", "")
        alt = image.get("alt", "")
        check(f"图片 alt：{src or '(空 src)'}", bool(alt), src)
        if not src or not src.startswith("images/"):
            check(f"图片为站内资源：{src or '(空 src)'}", False, src)
            continue
        path = PAGE_PATH.parent / src
        check(f"图片文件存在：{src}", path.is_file() and path.stat().st_size > 0)
        if path.is_file() and path.stat().st_size >= 8:
            check(f"图片为 PNG：{src}", path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n")
    referenced = {image.get("src", "") for image in page.imgs}
    for required in sorted(REQUIRED_IMAGES):
        check(f"页面引用 {required}", required in referenced)
    og_image = _meta(page, "og:image")
    check(
        "og:image 指向站内图片",
        og_image.startswith(CANONICAL + "images/") and (PAGE_PATH.parent / og_image.removeprefix(CANONICAL)).is_file(),
        og_image,
    )
    check("导航有 aria-label", any(nav.get("aria-label") for nav in page.navs))
    missing_anchors = [
        anchor.get("href", "")
        for anchor in page.anchors
        if anchor.get("href", "").startswith("#")
        and len(anchor.get("href", "")) > 1
        and anchor.get("href", "")[1:] not in page.ids
    ]
    check("页内锚点都有目标", not missing_anchors, str(missing_anchors))
    for index, table in enumerate(page.tables, start=1):
        check(f"表格 {index} 有 caption", bool(str(table.get("caption", "")).strip()))
        check(f"表格 {index} 的 th 都有 scope", int(table["th"]) > 0 and int(table["th_no_scope"]) == 0)
    check("比较表有横向滚动容器", 'class="table-wrap"' in html and "overflow-x:auto" in html)
    check("窄屏导航样式存在", "flex-wrap:wrap" in html and "@media (max-width:640px)" in html)

    # --- 统计钩子（用户 2026-12-26 已批准启用） ---------------------------
    check(
        "GoatCounter 钩子已启用为已批准站点代码 ka-ggg",
        re.search(r'window\.GOATCOUNTER_CODE\s*=\s*"ka-ggg"\s*;', html) is not None,
    )
    check("GoatCounter 脚本地址", "gc.zgo.at/count.js" in html)
    check("未静态加载外部脚本（按需钩子加载）", not page.external_scripts, str(page.external_scripts))
    check("隐私段说明使用 GoatCounter 且无 cookie", "GoatCounter" in text and "无 cookie" in text)

    # --- 输出 -------------------------------------------------------------
    total = len(failures)
    if total:
        print(f"FAIL：{total} 项检查未通过")
        for name, detail in failures:
            suffix = f" — {detail}" if detail else ""
            print(f"  ✗ {name}{suffix}")
        return 1
    print("PASS：落地页声明与仓库事实一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
