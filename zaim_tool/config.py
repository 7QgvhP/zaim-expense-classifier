"""設定（.env）の読み込みと、フォルダの場所の定義。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# リポジトリのルート（このファイルの1つ上のフォルダ）
ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT_DIR / ".env"
ENV_EXAMPLE_PATH = ROOT_DIR / ".env.example"
DATA_DIR = ROOT_DIR / "data"
SESSION_DIR = DATA_DIR / "session"
PHASE0_DIR = DATA_DIR / "phase0"


class ConfigError(Exception):
    """必要な設定が .env に無いときの例外。"""


@dataclass
class Settings:
    """.env から読み込んだ設定値。"""

    zaim_email: str
    zaim_password: str
    consumer_key: str
    consumer_secret: str
    access_token: str
    access_token_secret: str
    callback_url: str
    anthropic_api_key: str

    def require(self, *names: str) -> None:
        """指定した項目が空なら、分かりやすいメッセージで止める。"""
        missing = [n for n in names if not getattr(self, n)]
        if missing:
            env_names = ", ".join(_FIELD_TO_ENV[n] for n in missing)
            raise ConfigError(f".env に次の値を設定してください: {env_names}")


# Settings の項目名と .env のキー名の対応
_FIELD_TO_ENV = {
    "zaim_email": "ZAIM_EMAIL",
    "zaim_password": "ZAIM_PASSWORD",
    "consumer_key": "ZAIM_CONSUMER_KEY",
    "consumer_secret": "ZAIM_CONSUMER_SECRET",
    "access_token": "ZAIM_ACCESS_TOKEN",
    "access_token_secret": "ZAIM_ACCESS_TOKEN_SECRET",
    "callback_url": "ZAIM_CALLBACK_URL",
    "anthropic_api_key": "ANTHROPIC_API_KEY",
}


def load_settings() -> Settings:
    """.env を読み込んで Settings を返す。"""
    load_dotenv(ENV_PATH, override=True)
    values = {field: os.getenv(env, "").strip() for field, env in _FIELD_TO_ENV.items()}
    if not values["callback_url"]:
        values["callback_url"] = "https://zaim.net/"
    return Settings(**values)


def update_env_file(updates: dict[str, str], path: Path = ENV_PATH) -> None:
    """.env の指定キーの値を書き換える（無いキーは末尾に追加する）。

    .env が無い場合は .env.example をコピーして作る。値は画面に表示しない。
    """
    if path.exists():
        text = path.read_text(encoding="utf-8")
    elif ENV_EXAMPLE_PATH.exists() and path == ENV_PATH:
        text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    else:
        text = ""

    lines = text.splitlines()
    remaining = dict(updates)
    for i, line in enumerate(lines):
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if m and m.group(1) in remaining:
            key = m.group(1)
            lines[i] = f"{key}={remaining.pop(key)}"
    for key, value in remaining.items():
        lines.append(f"{key}={value}")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
