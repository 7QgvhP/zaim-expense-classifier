"""設定（.env）の読み込みと、フォルダの場所の定義。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

# リポジトリのルート（このファイルの1つ上のフォルダ）
ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT_DIR / ".env"
DATA_DIR = ROOT_DIR / "data"
SESSION_DIR = DATA_DIR / "session"
PHASE0_DIR = DATA_DIR / "phase0"
DB_PATH = DATA_DIR / "zaim.db"
# レポートの出力先（家計のデータを含むため、コミットしない）
REPORT_PATH = ROOT_DIR / "output" / "report.html"

# 同期の対象の始まり。家計簿をつけ始めた日で、それより前は自動取得だけの記録のため対象にしない
SYNC_START = date(2025, 1, 1)
# 週次の同期で取り直す月の数（今月を含む）。カードの明細は遅れて取り込まれることがあるため
WEEKLY_MONTHS = 2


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
