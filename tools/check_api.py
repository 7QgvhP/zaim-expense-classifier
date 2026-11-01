"""フェーズ0: Zaim API で何が取れて、何が書き換えられるかを確かめる。

使い方:
  # 取得の確認（直近3か月の明細を取得し、口座ごとの件数を表示する）
  python -m tools.check_api --months 3

  # 書き換えの確認（指定した支出1件のジャンルを一時的に変え、すぐ元に戻す）
  python -m tools.check_api --write-test <明細ID> --date <YYYY-MM-DD> --to-genre <ジャンルID>

取得した生データは data/phase0/ に保存する（個人の家計データなので、コミットされない）。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from typing import Any

from zaim_tool.config import PHASE0_DIR, ConfigError, load_settings
from zaim_tool.summary import summarize_money
from zaim_tool.zaim_api import ZaimApiError, ZaimClient

# 書き換えテストで、元の値をそのまま送り直す項目（送らない項目が消えるのを防ぐ）
PAYMENT_FIELDS = ("amount", "date", "category_id", "genre_id", "from_account_id", "comment", "name", "place")


def _save_json(name: str, data: Any) -> None:
    """data/phase0/ に JSON で保存する。"""
    PHASE0_DIR.mkdir(parents=True, exist_ok=True)
    (PHASE0_DIR / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _make_client() -> ZaimClient:
    settings = load_settings()
    settings.require("consumer_key", "consumer_secret", "access_token", "access_token_secret")
    return ZaimClient(
        settings.consumer_key,
        settings.consumer_secret,
        settings.access_token,
        settings.access_token_secret,
    )


def check_read(client: ZaimClient, months: int) -> None:
    """マスタと明細を取得し、集計結果を表示する。"""
    client.verify_user()
    print("認証: OK")

    categories = client.get_categories()
    genres = client.get_genres()
    accounts = client.get_accounts()
    _save_json("categories.json", categories)
    _save_json("genres.json", genres)
    _save_json("accounts.json", accounts)
    print(f"カテゴリ: {len(categories)} 件 / ジャンル: {len(genres)} 件 / 口座: {len(accounts)} 件")

    end = date.today()
    start = end - timedelta(days=31 * months)
    items = list(client.iter_money(start_date=start.isoformat(), end_date=end.isoformat()))
    _save_json("money.json", items)

    s = summarize_money(items, accounts)
    print()
    print(f"明細: {s['total']} 件（{start} 〜 {end} を指定、実際の範囲 {s['date_from']} 〜 {s['date_to']}）")
    print(f"種別ごと: {s['by_mode']}")
    print("口座ごと:")
    for name, count in s["by_account"].items():
        print(f"  {count:5d} 件  {name}")
    print(f"明細に含まれる項目: {', '.join(s['fields_seen'])}")
    print()
    print("確認してほしいこと:")
    print("  - 銀行・クレカなど、自動取得している口座が上の一覧に出ているか")
    print("  - 件数が、Zaim の画面で同じ期間を見たときの件数と合っているか")
    print(f"生データは {PHASE0_DIR} に保存しました（共有しないでください）。")


def _genre_label(genres: list[dict[str, Any]], genre_id: int) -> str:
    for g in genres:
        if int(g["id"]) == int(genre_id):
            return f"{g.get('name')} (genre_id={genre_id}, category_id={g.get('category_id')})"
    return f"不明 (genre_id={genre_id})"


def check_write(client: ZaimClient, money_id: int, day: str, to_genre: int) -> int:
    """支出1件のジャンルを書き換え、反映を確認してから元に戻す。"""
    genres = client.get_genres()
    target = next((g for g in genres if int(g["id"]) == to_genre), None)
    if target is None:
        print(f"ジャンルID {to_genre} が見つかりません。data/phase0/genres.json で確認してください。")
        return 1

    before = client.find_money(money_id, day)
    if before is None:
        print(f"{day} に ID {money_id} の明細が見つかりません。")
        return 1
    if before.get("mode") != "payment":
        print("書き換えテストは支出（payment）の明細だけに対応しています。")
        return 1

    # 書き込む前に、変更前の状態を必ず保存する
    _save_json(f"write_test_backup_{money_id}.json", before)

    print(f"対象: {before.get('date')} {before.get('amount')}円 {before.get('place') or before.get('name') or ''}")
    print(f"  変更前: {_genre_label(genres, before['genre_id'])}")
    print(f"  変更後: {_genre_label(genres, to_genre)}")
    if input("この明細を一時的に書き換えて、すぐ元に戻します。よろしいですか？ [y/N]: ").strip().lower() != "y":
        print("中止しました。")
        return 1

    original = {k: before[k] for k in PAYMENT_FIELDS if before.get(k) is not None}
    changed = {**original, "category_id": target["category_id"], "genre_id": to_genre}

    try:
        client.update_payment(money_id, changed)
    except ZaimApiError as e:
        print(f"書き換え: 失敗 → {e}")
        return 1

    after = client.find_money(money_id, day)
    ok = after is not None and int(after["genre_id"]) == to_genre
    print(f"書き換え: {'反映を確認' if ok else '反映されていない'}")

    # 元に戻す
    try:
        client.update_payment(money_id, original)
    except ZaimApiError as e:
        print(f"元に戻す: 失敗 → {e}")
        print(f"変更前の状態は {PHASE0_DIR / f'write_test_backup_{money_id}.json'} にあります。手で戻してください。")
        return 1
    restored = client.find_money(money_id, day)
    back = restored is not None and all(
        str(restored.get(k)) == str(v) for k, v in original.items()
    )
    print(f"元に戻す: {'完了（変更前と一致）' if back else '不一致あり。Zaim の画面で確認してください'}")
    return 0 if ok and back else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Zaim API の取得・書き換えの検証")
    parser.add_argument("--months", type=int, default=3, help="取得する期間（月数）")
    parser.add_argument("--write-test", type=int, metavar="ID", help="書き換えを試す支出の明細ID")
    parser.add_argument("--date", help="--write-test の明細の日付 (YYYY-MM-DD)")
    parser.add_argument("--to-genre", type=int, help="--write-test で一時的に設定するジャンルID")
    args = parser.parse_args()

    try:
        client = _make_client()
    except ConfigError as e:
        print(e)
        return 1

    try:
        if args.write_test:
            if not (args.date and args.to_genre):
                parser.error("--write-test には --date と --to-genre も指定してください")
            return check_write(client, args.write_test, args.date, args.to_genre)
        check_read(client, args.months)
        return 0
    except ZaimApiError as e:
        print(e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
