"""Zaim API（v2）の最小限のクライアント。

認証は OAuth 1.0a。API の仕様は https://dev.zaim.net/ を参照。
"""

from __future__ import annotations

from typing import Any, Iterator
from urllib.parse import parse_qs, urlparse

from requests_oauthlib import OAuth1Session

API_BASE = "https://api.zaim.net/v2"
REQUEST_TOKEN_URL = f"{API_BASE}/auth/request"
AUTHORIZE_URL = "https://auth.zaim.net/users/auth"
ACCESS_TOKEN_URL = f"{API_BASE}/auth/access"

# 明細一覧の1ページあたりの件数（Zaim の上限は 100）
PAGE_LIMIT = 100


class ZaimApiError(Exception):
    """API がエラーを返したときの例外。"""

    def __init__(self, status: int, body: str):
        super().__init__(f"Zaim API エラー (HTTP {status}): {body[:500]}")
        self.status = status
        self.body = body


def parse_verifier(text: str) -> str:
    """貼り付けられた文字列から oauth_verifier を取り出す。

    リダイレクト先の URL 全体でも、verifier の値だけでも受け付ける。
    """
    text = text.strip()
    if "oauth_verifier" in text:
        query = urlparse(text).query or text.split("?", 1)[-1]
        values = parse_qs(query).get("oauth_verifier")
        if values:
            return values[0]
    if not text or " " in text or "/" in text:
        raise ValueError("oauth_verifier を読み取れませんでした")
    return text


class ZaimClient:
    """アクセストークン取得済みの状態で使う API クライアント。"""

    def __init__(
        self,
        consumer_key: str,
        consumer_secret: str,
        access_token: str,
        access_token_secret: str,
        timeout: float = 30.0,
    ):
        self.session = OAuth1Session(
            consumer_key,
            client_secret=consumer_secret,
            resource_owner_key=access_token,
            resource_owner_secret=access_token_secret,
        )
        self.timeout = timeout

    def _request(self, method: str, path: str, params=None, data=None) -> dict[str, Any]:
        """API を呼び出し、JSON を辞書で返す。"""
        resp = self.session.request(
            method, f"{API_BASE}{path}", params=params, data=data, timeout=self.timeout
        )
        if resp.status_code >= 400:
            raise ZaimApiError(resp.status_code, resp.text)
        return resp.json()

    def verify_user(self) -> dict[str, Any]:
        """認証が通るか確認し、ユーザー情報を返す。"""
        return self._request("GET", "/home/user/verify")["me"]

    def get_categories(self) -> list[dict[str, Any]]:
        """利用者のカテゴリ一覧（収入・支出）を返す。"""
        return self._request("GET", "/home/category", params={"mapping": 1})["categories"]

    def get_genres(self) -> list[dict[str, Any]]:
        """利用者のジャンル（サブカテゴリ）一覧を返す。"""
        return self._request("GET", "/home/genre", params={"mapping": 1})["genres"]

    def get_accounts(self) -> list[dict[str, Any]]:
        """利用者の口座一覧を返す。"""
        return self._request("GET", "/home/account", params={"mapping": 1})["accounts"]

    def iter_money(
        self, start_date: str | None = None, end_date: str | None = None
    ) -> Iterator[dict[str, Any]]:
        """入出金の明細を、ページをめくりながら1件ずつ返す。日付は YYYY-MM-DD。"""
        page = 1
        while True:
            params: dict[str, Any] = {"mapping": 1, "limit": PAGE_LIMIT, "page": page}
            if start_date:
                params["start_date"] = start_date
            if end_date:
                params["end_date"] = end_date
            items = self._request("GET", "/home/money", params=params).get("money", [])
            yield from items
            if len(items) < PAGE_LIMIT:
                return
            page += 1

    def find_money(self, money_id: int, date: str) -> dict[str, Any] | None:
        """指定日の明細から、ID が一致するものを探す（単体取得の API が無いため）。"""
        for item in self.iter_money(start_date=date, end_date=date):
            if int(item["id"]) == int(money_id):
                return item
        return None

    def update_payment(self, money_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        """支出の明細を更新する。fields には amount と date を必ず含める。"""
        data = {"mapping": 1, **fields}
        return self._request("PUT", f"/home/money/payment/{money_id}", data=data)
