"""コマンドの入口（python -m zaim_tool <コマンド>）。

いまあるコマンド:
  sync      Zaim の明細を取得して DB に保存する
  report    DB から分析用の HTML レポートを作る（Zaim には接続しない）
  classify  支出をルールで分類する（いまは --dry-run のみ。Zaim には書き込まない）
  rules     ルールの確認（check）、下書きづくり（draft）、ジャンルの一覧（genres）
"""

from __future__ import annotations

import argparse
import sys
from datetime import date

from zaim_tool import __version__
from zaim_tool.config import DB_PATH, REPORT_PATH, SYNC_START, WEEKLY_MONTHS, ConfigError, load_settings

# 月ごとの取得の間にあける時間（ミリ秒）。Zaim に負担をかけないため
FETCH_WAIT_MS = 3000


def choose_months(args: argparse.Namespace, today: date) -> tuple[list[str], str]:
    """同期する月のリストと、実行の種類（weekly / all / range）を返す。"""
    from zaim_tool.sync import months_between, parse_month, recent_months

    if args.all:
        return months_between(SYNC_START, today), "all"
    if args.from_month:
        start = parse_month(args.from_month)
        if start < date(SYNC_START.year, SYNC_START.month, 1):
            print(f"{SYNC_START:%Y-%m} より前は対象外のため、{SYNC_START:%Y-%m} から取得します。")
            start = SYNC_START
        return months_between(start, today), "range"
    return recent_months(today, WEEKLY_MONTHS, SYNC_START), "weekly"


def cmd_sync(args: argparse.Namespace) -> int:
    # Playwright は時間のかかる読み込みなので、コマンドを使うときだけ読み込む
    from playwright.sync_api import sync_playwright

    from zaim_tool import browser as zb
    from zaim_tool.db import connect
    from zaim_tool.sync import sync
    from zaim_tool.zaim_web import BrowserClient, ZaimWebError

    try:
        months, mode = choose_months(args, date.today())
    except ValueError as e:
        print(e)
        return 2
    print(f"同期する月: {months[0][:4]}-{months[0][4:]} 〜 {months[-1][:4]}-{months[-1][4:]}（{len(months)} か月）")
    settings = load_settings()
    conn = connect(DB_PATH)
    try:
        with sync_playwright() as p:
            browser = zb.launch(p, headless=args.headless)
            try:
                page = zb.new_context(browser).new_page()
                zb.ensure_login(page, settings, interactive=not args.headless)
                client = BrowserClient(page)
                result = sync(
                    conn, client, months, mode, SYNC_START,
                    wait=lambda: page.wait_for_timeout(FETCH_WAIT_MS),
                )
            finally:
                browser.close()
    except (ConfigError, zb.LoginError, ZaimWebError) as e:
        print(f"同期できませんでした: {e}")
        print("DB の明細は変更していません。")
        return 1
    finally:
        conn.close()

    print()
    print(f"同期しました（実行番号 {result.run_id}）: 追加 {result.total('added')}、更新 {result.total('updated')}、"
          f"変化なし {result.total('unchanged')}、復活 {result.total('restored')}、削除の印 {result.total('deleted')}")
    for w in result.warnings:
        print(f"注意: {w}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    from pathlib import Path

    from zaim_tool.db import connect
    from zaim_tool.report import write_report

    if not DB_PATH.exists():
        print("DB がありません。先に python -m zaim_tool sync --all を実行してください。")
        return 1
    conn = connect(DB_PATH)
    try:
        path = write_report(conn, SYNC_START.isoformat(), Path(args.output) if args.output else REPORT_PATH)
    finally:
        conn.close()
    print(f"レポートを作りました: {path}")
    print("家計のデータが入っているので、人に送ったり、公開したりしないでください。")
    if args.open:
        import webbrowser

        webbrowser.open(path.resolve().as_uri())
    return 0


def _open_db():
    from zaim_tool.db import connect

    if not DB_PATH.exists():
        print("DB がありません。先に python -m zaim_tool sync --all を実行してください。")
        return None
    return connect(DB_PATH)


def _load_rules(conn):
    """ルールを読み、ジャンルに対応づける。誤りがあれば表示して None を返す。"""
    from zaim_tool.rules import RULES_PATH, RuleError, load_rules, resolve_genres

    try:
        rules = load_rules(RULES_PATH)
    except RuleError as e:
        print(f"ルールの誤り: {e}")
        return None
    problems = resolve_genres(rules, conn)
    for p in problems:
        print(f"注意: {p}（このルールは使いません）")
    return rules


def cmd_classify(args: argparse.Namespace) -> int:
    from zaim_tool.classify import STATUS_TEXT, run_dry

    if not args.dry_run:
        print("Zaim への書き込みは、まだ使えません（段階 3c で追加します）。--dry-run を付けて実行してください。")
        return 2
    conn = _open_db()
    if conn is None:
        return 1
    try:
        rules = _load_rules(conn)
        if rules is None:
            return 1
        summary, path, run_id = run_dry(conn, rules, args.mode, SYNC_START.isoformat())
    finally:
        conn.close()
    mode_text = "週次（未分類・その他だけ）" if args.mode == "weekly" else "全件チェック"
    print(f"分類の試し（{mode_text}、実行番号 {run_id}）: 対象 {summary['targets']} 件。Zaim には書き込んでいません。")
    for key in ("change", "same", "no_rule"):
        print(f"  {STATUS_TEXT[key]}: {summary[key]} 件")
    if summary["by_rule"]:
        print("ルールごと（変える / 今と同じ）:")
        for rule_id, c in summary["by_rule"].items():
            print(f"  {rule_id}: {c.get('change', 0)} / {c.get('same', 0)}")
    print(f"結果の一覧: {path}")
    print("（家計のデータが入っているので、共有しないでください。上の件数は共有してかまいません）")
    return 0


def cmd_rules(args: argparse.Namespace) -> int:
    conn = _open_db()
    if conn is None:
        return 1
    try:
        if args.action == "genres":
            from zaim_tool.rules import genre_lookup

            current = None
            for (category, label), _ in sorted(genre_lookup(conn).items(), key=lambda kv: kv[1]):
                if category != current:
                    print(category)
                    current = category
                print(f"  {label}")
            return 0
        rules = _load_rules(conn)
        if rules is None:
            return 1
        if args.action == "check":
            from zaim_tool.classify import judge, select_targets

            usable = [r for r in rules if r.genre_id is not None]
            print(f"ルール: {len(rules)} 件（使えるもの {len(usable)} 件）")
            judgments = judge(rules, select_targets(conn, "full", SYNC_START.isoformat()))
            hits: dict[str, int] = {}
            for j in judgments:
                if j.rule:
                    hits[j.rule.id] = hits.get(j.rule.id, 0) + 1
            for r in rules:
                print(f"  {r.id}: 当てはまる支出 {hits.get(r.id, 0)} 件")
            unused = [r.id for r in usable if not hits.get(r.id)]
            if unused:
                print(f"注意: どの支出にも当てはまらないルール: {', '.join(unused)}")
            return 0
        from zaim_tool.classify import draft_rules
        from zaim_tool.rules import DRAFT_PATH

        text, count = draft_rules(conn, rules)
        DRAFT_PATH.write_text(text + "\n", encoding="utf-8", newline="\n")
        print(f"ルールの下書きを {count} 件作りました: {DRAFT_PATH}")
        print("確かめて、使うものだけを rules/rules.yaml に写してください（id は重複しないように）。")
        return 0
    finally:
        conn.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m zaim_tool", description="Zaim 家計分析・自動分類ツール")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync", help="Zaim の明細を取得して DB に保存する")
    group = p_sync.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help=f"{SYNC_START:%Y-%m} から今月までを取得する（初回用）")
    group.add_argument("--from", dest="from_month", metavar="YYYY-MM", help="指定した月から今月までを取得する")
    p_sync.add_argument("--headless", action="store_true", help="ブラウザの画面を表示しない")
    p_sync.set_defaults(func=cmd_sync)

    p_report = sub.add_parser("report", help="DB から分析用の HTML レポートを作る")
    p_report.add_argument("--open", action="store_true", help="作った後に、ブラウザで開く")
    p_report.add_argument("--output", metavar="PATH", help=f"出力先（既定: {REPORT_PATH.relative_to(REPORT_PATH.parents[1])}）")
    p_report.set_defaults(func=cmd_report)

    p_cls = sub.add_parser("classify", help="支出をルールで分類する（いまは --dry-run のみ）")
    p_cls.add_argument("--mode", choices=("weekly", "full"), default="weekly",
                       help="weekly: 未分類・その他だけ（既定） / full: すべての支出")
    p_cls.add_argument("--dry-run", action="store_true", help="Zaim に書き込まず、判定の結果だけを出す")
    p_cls.set_defaults(func=cmd_classify)

    p_rules = sub.add_parser("rules", help="ルールの確認・下書き・ジャンルの一覧")
    p_rules.add_argument("action", choices=("check", "draft", "genres"),
                         help="check: 誤りと当てはまる数を確かめる / draft: お店の履歴から下書きを作る / genres: ジャンルの一覧")
    p_rules.set_defaults(func=cmd_rules)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
