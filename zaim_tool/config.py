"""設定（.env）の読み込みと、フォルダの場所の定義。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# リポジトリのルート（このファイルの1つ上のフォルダ）
ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT_DIR / ".env"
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
    "anthropic_api_key": "ANTHROPIC_API_KEY",
}


def load_settings() -> Settings:
    """.env を読み込んで Settings を返す。"""
    load_dotenv(ENV_PATH, override=True)
    values = {field: os.getenv(env, "").strip() for field, env in _FIELD_TO_ENV.items()}
    return Settings(**values)
