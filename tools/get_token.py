"""Zaim API のアクセストークンを取得して、.env に書き込む。

使い方: python -m tools.get_token
事前に .env に ZAIM_CONSUMER_KEY と ZAIM_CONSUMER_SECRET を入れておくこと。
トークンの値は画面に表示しない。
"""

from __future__ import annotations

import sys
import webbrowser

from requests_oauthlib import OAuth1Session

from zaim_tool.config import ConfigError, load_settings, update_env_file
from zaim_tool.zaim_api import (
    ACCESS_TOKEN_URL,
    AUTHORIZE_URL,
    REQUEST_TOKEN_URL,
    ZaimClient,
    parse_verifier,
)


def main() -> int:
    settings = load_settings()
    try:
        settings.require("consumer_key", "consumer_secret")
    except ConfigError as e:
        print(e)
        return 1

    # 1. リクエストトークンを取得する
    oauth = OAuth1Session(
        settings.consumer_key,
        client_secret=settings.consumer_secret,
        callback_uri=settings.callback_url,
    )
    request_token = oauth.fetch_request_token(REQUEST_TOKEN_URL)

    # 2. ブラウザで利用者に許可してもらう
    auth_url = oauth.authorization_url(AUTHORIZE_URL)
    print("ブラウザで Zaim の認可画面を開きます。開かない場合は、次のURLを開いてください。")
    print(auth_url)
    webbrowser.open(auth_url)
    print()
    print("「許可する」を押すと、別のページ（コールバックURL）へ移動します。")
    pasted = input("移動先のURL全体（または oauth_verifier の値）を貼り付けて Enter: ")
    try:
        verifier = parse_verifier(pasted)
    except ValueError as e:
        print(e)
        return 1

    # 3. アクセストークンと交換する
    oauth = OAuth1Session(
        settings.consumer_key,
        client_secret=settings.consumer_secret,
        resource_owner_key=request_token["oauth_token"],
        resource_owner_secret=request_token["oauth_token_secret"],
        verifier=verifier,
    )
    tokens = oauth.fetch_access_token(ACCESS_TOKEN_URL)

    update_env_file(
        {
            "ZAIM_ACCESS_TOKEN": tokens["oauth_token"],
            "ZAIM_ACCESS_TOKEN_SECRET": tokens["oauth_token_secret"],
        }
    )
    print("アクセストークンを .env に保存しました。")

    # 4. 取得したトークンで認証が通るか確認する
    client = ZaimClient(
        settings.consumer_key,
        settings.consumer_secret,
        tokens["oauth_token"],
        tokens["oauth_token_secret"],
    )
    client.verify_user()
    print("認証の確認: OK（次は python -m tools.check_api を実行してください）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
