"""通信の中身（JSON・フォーム）から、値を捨てて「項目名と型」だけを取り出す。

Zaim の Web 画面が裏でやり取りしているデータの形を調べるために使う。
値（店名、金額、メモ、ID など）は残さないので、結果は共有してよい。
"""

from __future__ import annotations

import json
import re
from html import unescape
from typing import Any
from urllib.parse import parse_qsl

from zaim_tool.html_mask import mask_url

# 配列のうち、項目名を集めるために見る要素の数
SAMPLE_ITEMS = 20
# 値を残してよい項目（個人データではなく、送信の方法を表すもの）
SHOW_VALUE_KEYS = {"_method"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}")


def mask_key(key: str) -> str:
    """項目名の数字を 0 に、英数字以外（日本語など）を ＊ にする。"""
    key = re.sub(r"\d", "0", key)
    return re.sub(r"[^\x00-\x7f]+", "＊", key)


def type_hint(value: Any) -> str:
    """値を、型と形だけの説明にする（値そのものは出さない）。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return f"int({len(str(abs(value)))}桁)"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        if value == "":
            return "str(空)"
        if DATE_RE.match(value):
            return "str(日付)"
        if DATETIME_RE.match(value):
            return "str(日時)"
        if value.lstrip("-").isdigit():
            return f"str(数字{len(value.lstrip('-'))}桁)"
        return "str"
    return type(value).__name__


def _merge_dicts(items: list[Any]) -> dict[str, Any] | None:
    """配列の要素が辞書なら、先頭のいくつかの項目名をまとめた辞書を返す。"""
    dicts = [i for i in items[:SAMPLE_ITEMS] if isinstance(i, dict)]
    if not dicts:
        return None
    merged: dict[str, Any] = {}
    for d in dicts:
        for k, v in d.items():
            if k not in merged or merged[k] is None:
                merged[k] = v
    return merged


def describe_json(value: Any, indent: int = 0, max_depth: int = 8) -> list[str]:
    """JSON の値を、項目名と型の木（行のリスト）にする。"""
    pad = "  " * indent
    if indent >= max_depth:
        return [f"{pad}…（深すぎるので省略）"]
    if isinstance(value, dict):
        if not value:
            return [f"{pad}{{}}"]
        # キーがすべて数字なら（IDを鍵にした辞書）、1つだけ例として示す
        if all(re.fullmatch(r"\d+", str(k)) for k in value):
            first = next(iter(value.values()))
            return [f"{pad}{{<数字のキー> × {len(value)}件}}:"] + describe_json(first, indent + 1, max_depth)
        lines = []
        for k, v in value.items():
            if isinstance(v, (dict, list)):
                lines.append(f"{pad}{mask_key(str(k))}:")
                lines += describe_json(v, indent + 1, max_depth)
            else:
                lines.append(f"{pad}{mask_key(str(k))}: {type_hint(v)}")
        return lines
    if isinstance(value, list):
        if not value:
            return [f"{pad}[] (0件)"]
        merged = _merge_dicts(value)
        if merged is not None:
            return [f"{pad}[{len(value)}件] 要素:"] + describe_json(merged, indent + 1, max_depth)
        return [f"{pad}[{len(value)}件] 要素: {type_hint(value[0])}"]
    return [f"{pad}{type_hint(value)}"]


def describe_form(body: str) -> list[str]:
    """フォーム（a=1&b=2 の形）の送信内容を、項目名と型の一覧にする。"""
    lines = []
    for k, v in parse_qsl(body, keep_blank_values=True):
        hint = f"\"{v}\"" if k in SHOW_VALUE_KEYS and v.isalpha() else type_hint(v)
        lines.append(f"{mask_key(k)}: {hint}")
    return lines


def describe_body(body: str | None, content_type: str = "") -> list[str]:
    """送受信の本文を、種類に応じて説明する。"""
    if not body:
        return []
    text = body.strip()
    if "json" in content_type or text[:1] in ("{", "["):
        try:
            return describe_json(json.loads(text))
        except ValueError:
            pass
    if "x-www-form-urlencoded" in content_type or ("=" in text and "<" not in text and " " not in text):
        return describe_form(text)
    return [f"（{content_type or '不明な種類'}、{len(body)} 文字。形は解析しない）"]


def describe_url(url: str) -> str:
    """URL を、パスは伏せ字に、クエリの値は型と形（例: str(数字6桁)）にして返す。"""
    path, _, query = url.partition("?")
    if not query:
        return mask_url(path)
    parts = [f"{mask_key(k)}={type_hint(v)}" for k, v in parse_qsl(query, keep_blank_values=True)]
    return mask_url(path) + "?" + "&".join(parts)


# HTML に埋め込まれた JSON（React の初期データなど）を探すための正規表現
_SCRIPT_RE = re.compile(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.S | re.I)
_DATA_ATTR_RE = re.compile(r"\s(data-[\w-]+)=([\"'])(.*?)\2", re.I | re.S)
# スクリプトの中の「名前 = {」「名前: [」など（JSON の始まり）
_ASSIGN_RE = re.compile(r"([A-Za-z_$][\w$.]*)\s*[=:(]\s*(?=[\[{])")
# スクリプトの中の JSON.parse('...')
_JSON_PARSE_RE = re.compile(r"JSON\.parse\(\s*(['\"])(.*?)(?<!\\)\1\s*\)", re.S)


def _scan_script(body: str, index: int, found: list[tuple[str, Any]]) -> None:
    """スクリプトの中から、JSON として読める値を取り出す（入れ子の重複は除く）。"""
    decoder = json.JSONDecoder()
    end = 0
    for m in _ASSIGN_RE.finditer(body):
        if m.start() < end:
            continue  # すでに取り出した値の内側
        try:
            value, end = decoder.raw_decode(body, m.end())
        except ValueError:
            continue
        if isinstance(value, (dict, list)) and value:
            found.append((f"script #{index} の {mask_key(m.group(1))}", value))
    for m in _JSON_PARSE_RE.finditer(body):
        try:
            text = json.loads('"' + m.group(2).replace('"', '\\"').replace("\\'", "'") + '"')
            found.append((f"script #{index} の JSON.parse", json.loads(text)))
        except ValueError:
            continue


def extract_embedded_json(html: str) -> list[tuple[str, Any]]:
    """HTML に埋め込まれた JSON を取り出す。戻り値は (どこにあったか, 値) のリスト。"""
    found: list[tuple[str, Any]] = []
    for i, m in enumerate(_SCRIPT_RE.finditer(html)):
        if re.search(r"\ssrc=", m.group("attrs"), re.I):
            continue  # 外部のスクリプトは中身がない
        body = m.group("body")
        if re.search(r"application/(?:json|ld\+json)", m.group("attrs"), re.I):
            try:
                found.append((f"script #{i}（application/json）", json.loads(body)))
            except ValueError:
                pass
            continue
        _scan_script(body, i, found)
    for m in _DATA_ATTR_RE.finditer(html):
        value = unescape(m.group(3)).strip()
        if value[:1] not in ("{", "["):
            continue
        try:
            found.append((f"属性 {m.group(1)}", json.loads(value)))
        except ValueError:
            continue
    return found


def summarize_scripts(html: str) -> str:
    """インラインのスクリプトの数と大きさを返す（埋め込みデータが見つからないときの手がかり）。"""
    sizes = [
        len(m.group("body"))
        for m in _SCRIPT_RE.finditer(html)
        if not re.search(r"\ssrc=", m.group("attrs"), re.I) and m.group("body").strip()
    ]
    return f"インラインのスクリプト {len(sizes)} 個（大きい順: {sorted(sizes, reverse=True)[:5]} 文字）"
