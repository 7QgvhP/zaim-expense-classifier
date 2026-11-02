"""画面の HTML から個人データを伏せ字にして、構造だけを残す。

ブラウザで書き換える仕組みを作るには、画面の構造（タグ、クラス、フォームの項目名）が必要だが、
明細の中身（店名、金額、メモ）や、ログインに関わる値は共有できない。そこで、
- 文字は、ボタンや見出しなどの UI の表記だけを残し、ほかは「＊」に置き換える
- 属性の値は、構造を表すもの（class, id, name, type など）だけを残す
- 数字は 0 に置き換える（明細IDなどを伏せるため。桁数は分かるようにする）
- script, style, svg などの中身は捨てる
"""

from __future__ import annotations

import re
from html import escape
from html.parser import HTMLParser

# 文字を残す要素（UI の表記で、個人データを含みにくいもの）
KEEP_TEXT_TAGS = {"button", "label", "th", "legend", "h1", "h2", "h3", "h4", "h5", "h6", "title"}
# 中身ごと捨てる要素
DROP_TAGS = {"script", "style", "svg", "noscript", "iframe", "template"}
# 値を（数字を伏せたうえで）残す属性
KEEP_ATTRS = {
    "class", "id", "name", "type", "role", "for", "method", "action", "href", "src",
    "placeholder", "data-toggle", "data-target", "data-bs-toggle", "data-bs-target",
}
# URL として伏せる属性（パスの形は残し、数字・日本語・クエリの値を伏せる）
URL_ATTRS = {"href", "src", "action", "data-url", "data-path"}
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


def _mask_digits(value: str) -> str:
    return re.sub(r"\d", "0", value)


def mask_url(value: str) -> str:
    """URL のクエリの値を伏せ、数字を 0 にする（パスの形は残す）。"""
    path, _, query = value.partition("?")
    # 数字（IDなど）と、日本語など英数字以外の文字（店名などが入りうる）を伏せる
    path = re.sub(r"[^\x00-\x7f]+|%[0-9A-Fa-f]{2}(?:%[0-9A-Fa-f]{2})*", "＊", _mask_digits(path))
    if not query:
        return path
    keys = [part.split("=", 1)[0] for part in query.split("&") if part]
    return path + "?" + "&".join(f"{k}=＊" for k in keys)


def _mask_text(text: str) -> str:
    """空白以外の文字を伏せる（長さは最大10文字に丸める）。"""
    stripped = text.strip()
    if not stripped:
        return text
    return "＊" * min(len(stripped), 10)


class _Masker(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[str] = []
        self.drop_depth = 0

    def _attrs(self, attrs: list[tuple[str, str | None]]) -> str:
        parts = []
        for name, value in attrs:
            if value is None:
                parts.append(f" {name}")
            elif name in URL_ATTRS:
                parts.append(f' {name}="{escape(mask_url(value))}"')
            elif name in KEEP_ATTRS:
                parts.append(f' {name}="{escape(_mask_digits(value))}"')
            else:
                # value, title, data-* など、中身を含みうる属性は、名前だけ残す
                parts.append(f' {name}="＊"')
        return "".join(parts)

    def handle_starttag(self, tag, attrs):
        if self.drop_depth or tag in DROP_TAGS:
            if tag not in VOID_TAGS:
                self.drop_depth += 1
            return
        self.out.append(f"<{tag}{self._attrs(attrs)}>")
        if tag not in VOID_TAGS:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if self.drop_depth or tag in DROP_TAGS:
            return
        self.out.append(f"<{tag}{self._attrs(attrs)}/>")

    def handle_endtag(self, tag):
        if self.drop_depth:
            if tag not in VOID_TAGS:
                self.drop_depth -= 1
            return
        if tag in VOID_TAGS:
            return
        self.out.append(f"</{tag}>")
        if tag in self.stack:
            while self.stack and self.stack.pop() != tag:
                pass

    def handle_data(self, data):
        if self.drop_depth:
            return
        if any(t in KEEP_TEXT_TAGS for t in self.stack):
            self.out.append(escape(_mask_digits(data)))
        else:
            self.out.append(_mask_text(data))

    def handle_comment(self, data):
        pass  # コメントは捨てる


def mask_html(html: str) -> str:
    """HTML から個人データを伏せた文字列を返す。"""
    m = _Masker()
    m.feed(html)
    m.close()
    return "".join(m.out)
