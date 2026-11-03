"""ルールで決められなかった支出を、Claude で判定する（段階 3b）。

- モデルは Claude Haiku 5.5（仕様の「小型モデルを既定」）。手間のかからない判定なので effort は low
- BATCH_SIZE 件ずつまとめて1回で送り、答えは JSON スキーマで形を固定する
  （ジャンルは候補の一覧から選ぶ形にするので、存在しないジャンルは返らない）
- 渡すもの: お店・品目・メモ・口座・金額・今のジャンル・同じお店で過去に使ったジャンル（日付は渡さない）
- 共通の部分（指示・ジャンルの一覧・分類の方針）は、プロンプトキャッシュで使い回す
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol

MODEL = "claude-haiku-5-5"
EFFORT = "low"
BATCH_SIZE = 20
MAX_TOKENS = 8000
CONFIDENCE_THRESHOLD = 0.7
# 判定のしかたを変えたら上げる（記録した判定を使い回すかどうかの判断に使う）
PROMPT_VERSION = "1"

# 料金（米ドル / 100万トークン）。Claude Haiku 5.5 の公開価格。キャッシュは書き込み 1.25 倍・読み込み 0.1 倍の概算
PRICE_USD_PER_MTOK = {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01}
USD_JPY = 155  # 費用を円で示すための換算（概算）
MONTHLY_BUDGET_JPY = 300  # 月の費用の目安（仕様）
# 見積もりで使う、1件あたりの出力トークン数（理由の文と、考える分を含めた概算）
EST_OUTPUT_TOKENS_PER_ITEM = 80
EST_OUTPUT_TOKENS_PER_BATCH = 300

INSTRUCTIONS = """あなたは家計簿アプリ Zaim の支出の明細を、ジャンルに分類する担当です。

明細ごとに、下の「ジャンルの一覧」から最も当てはまるものを1つ選んでください。
- 手がかり: お店（store）、品目（item）、メモ（memo）、支払元の口座（account）、金額（amount）、
  今のジャンル（current）、同じお店で過去に使ったジャンルと回数（history）
- history があれば強い手がかりにする。ただし品目やメモが明らかに違う内容を示すときは、そちらを優先する
- 「その他」や「未分類」のジャンルは、ほかにどれも当てはまらないときだけ選ぶ
- confidence は、選んだジャンルが正しい確からしさ（0〜1）。手がかりが乏しい・複数の候補で迷うときは低くする
- reason は、判断の理由を日本語で短く（40字程度まで）
- 分類の方針（ユーザーが書いたもの）があれば、それに従う
- 入力のすべての明細（key）について、1件ずつ答える"""


class ClaudeClient(Protocol):
    """anthropic.Anthropic のうち、ここで使う部分（テストでは偽物に差し替える）。"""

    messages: Any


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    requests: int = 0

    def add(self, u: Any) -> None:
        self.input_tokens += getattr(u, "input_tokens", 0) or 0
        self.output_tokens += getattr(u, "output_tokens", 0) or 0
        self.cache_write_tokens += getattr(u, "cache_creation_input_tokens", 0) or 0
        self.cache_read_tokens += getattr(u, "cache_read_input_tokens", 0) or 0
        self.requests += 1

    def cost_jpy(self) -> float:
        p = PRICE_USD_PER_MTOK
        usd = (self.input_tokens * p["input"] + self.output_tokens * p["output"]
               + self.cache_write_tokens * p["cache_write"] + self.cache_read_tokens * p["cache_read"]) / 1_000_000
        return usd * USD_JPY

    def to_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
            "cache_write_tokens": self.cache_write_tokens, "cache_read_tokens": self.cache_read_tokens,
            "cost_jpy": round(self.cost_jpy(), 2),
        }


@dataclass
class AiResult:
    genre_id: int | None
    confidence: float
    reason: str
    error: str = ""


@dataclass
class Genre:
    id: int
    category: str
    label: str

    @property
    def key(self) -> str:
        return f"{self.category} / {self.label}"


@dataclass
class ClaudeJudge:
    client: ClaudeClient
    genres: list[Genre]
    guidelines: str = ""
    usage: Usage = field(default_factory=Usage)

    def __post_init__(self) -> None:
        self.by_key = {g.key: g for g in self.genres}

    # ---- プロンプト ----
    def system_blocks(self) -> list[dict[str, Any]]:
        genre_lines = "\n".join(f"- {g.key}" for g in self.genres)
        text = f"{INSTRUCTIONS}\n\n## ジャンルの一覧（カテゴリ / ジャンル）\n{genre_lines}"
        if self.guidelines.strip():
            text += f"\n\n## 分類の方針（ユーザーが書いたもの）\n{self.guidelines.strip()}"
        # 共通の部分なので、キャッシュして使い回す
        return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]

    def output_schema(self) -> dict[str, Any]:
        return {
            "type": "json_schema",
            "schema": {
                "type": "object",
                "properties": {
                    "results": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "key": {"type": "string"},
                                "genre": {"type": "string", "enum": [g.key for g in self.genres]},
                                "confidence": {"type": "number"},
                                "reason": {"type": "string"},
                            },
                            "required": ["key", "genre", "confidence", "reason"],
                            "additionalProperties": False,
                        },
                    }
                },
                "required": ["results"],
                "additionalProperties": False,
            },
        }

    @staticmethod
    def user_message(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        body = json.dumps(items, ensure_ascii=False, indent=1)
        return [{"role": "user", "content": f"次の明細を分類してください。\n{body}"}]

    # ---- 見積もりと判定 ----
    def estimate_jpy(self, all_items: list[dict[str, Any]]) -> float:
        """全件を判定したときの費用の見込み（円）。最初のまとまりの入力トークン数から見積もる。"""
        if not all_items:
            return 0.0
        first = all_items[:BATCH_SIZE]
        counted = self.client.messages.count_tokens(
            model=MODEL, system=self.system_blocks(), messages=self.user_message(first)
        )
        batches = -(-len(all_items) // BATCH_SIZE)
        per_item_input = counted.input_tokens / len(first)
        p = PRICE_USD_PER_MTOK
        input_usd = per_item_input * len(all_items) * p["input"]
        output_usd = (len(all_items) * EST_OUTPUT_TOKENS_PER_ITEM + batches * EST_OUTPUT_TOKENS_PER_BATCH) * p["output"]
        return (input_usd + output_usd) / 1_000_000 * USD_JPY

    def judge_batch(self, items: list[dict[str, Any]]) -> dict[str, AiResult]:
        """まとまり1つを判定する。答えが無い・形が違う明細は error にする。"""
        response = self.client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=self.system_blocks(),
            messages=self.user_message(items),
            output_config={"effort": EFFORT, "format": self.output_schema()},
        )
        self.usage.add(response.usage)
        keys = [it["key"] for it in items]
        if response.stop_reason != "end_turn":
            why = {"refusal": "Claude が判定を断った", "max_tokens": "答えが長すぎて途中で切れた"}.get(
                response.stop_reason, f"想定外の終わり方（{response.stop_reason}）")
            return {k: AiResult(None, 0.0, "", why) for k in keys}
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            results = json.loads(text)["results"]
        except (ValueError, KeyError, TypeError):
            return {k: AiResult(None, 0.0, "", "答えの形が想定と違った") for k in keys}
        out: dict[str, AiResult] = {}
        for r in results:
            genre = self.by_key.get(r.get("genre"))
            if r.get("key") not in keys or r.get("key") in out:
                continue
            conf = min(max(float(r.get("confidence") or 0), 0.0), 1.0)
            out[r["key"]] = (AiResult(genre.id, conf, str(r.get("reason") or "")[:200]) if genre
                             else AiResult(None, 0.0, "", "一覧に無いジャンルが返った"))
        for k in keys:
            out.setdefault(k, AiResult(None, 0.0, "", "この明細の答えが無かった"))
        return out
