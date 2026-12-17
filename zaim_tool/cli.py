"""コマンドの入口（python -m zaim_tool <コマンド>）。

いまあるコマンド:
  sync      Zaim の明細を取得して DB に保存する
  report    DB から分析用の HTML レポートを作る（Zaim には接続しない）
  classify  支出をルールと Claude で分類し、Zaim に書き込む（--dry-run で書き込まずに試す。
            全件チェックは、試しの CSV で印を付けた明細を --from-csv で書き込む）
  undo      classify の書き換えを取り消す
  rules     ルールの確認（check）、下書きづくり（draft）、ジャンルの一覧（genres）
  weekly    週次の自動実行（同期 → 分類と書き込み → レポート → 通知）。タスク スケジューラから使う
  schedule  週次の自動実行を、タスク スケジューラに登録する・外す・状態を見る・今すぐ動かす・通知を試す
  app       ブラウザで開くアプリ（ボタンで同期・レポートなどを動かす）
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
                if getattr(args, "refresh", False):
                    args.refresh_result = _refresh(page)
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
    refreshed = getattr(args, "refresh_result", None)
    if refreshed is not None:
        for note in refreshed.notes():
            print(f"注意: {note}")
    return 0


def _refresh(page):
    """連携サービスの「データを更新する」を押して、取り込みを待つ（週次の同期の前に使う）。
    うまくいかなくても同期は止めず、今の Zaim のデータで続ける。"""
    from playwright.sync_api import Error as PlaywrightError

    from zaim_tool.refresh import RefreshResult, refresh_accounts

    print("連携サービスのデータを更新します（銀行・カードからの取り込みを Zaim に頼みます）。")
    try:
        return refresh_accounts(page)
    except PlaywrightError as e:
        print(f"「データを更新する」を押せませんでした: {str(e).splitlines()[0][:200]}")
        print("今の Zaim のデータで同期します。")
        return RefreshResult(problem="データの更新を押せず、更新前のデータで同期しました")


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


def _make_claude_judge(conn):
    """Claude での判定の準備。API キーが無ければ None（理由を表示する）。"""
    import anthropic

    from zaim_tool.ai_judge import ClaudeJudge, Genre
    from zaim_tool.rules import GUIDELINES_PATH, genre_lookup

    settings = load_settings()
    try:
        settings.require("anthropic_api_key")
    except ConfigError as e:
        print(e)
        return None
    genres = [Genre(gid, cat, label) for (cat, label), gid in sorted(genre_lookup(conn).items(), key=lambda kv: kv[1])]
    guidelines = GUIDELINES_PATH.read_text(encoding="utf-8") if GUIDELINES_PATH.exists() else ""
    return ClaudeJudge(anthropic.Anthropic(api_key=settings.anthropic_api_key), genres, guidelines)


def _zaim_session(headless: bool):
    """ログイン済みの Zaim を開き、書き込みに使う Session を返すコンテキスト（閉じるとブラウザも閉じる）。"""
    from contextlib import contextmanager

    from playwright.sync_api import sync_playwright

    from zaim_tool import browser as zb
    from zaim_tool.apply import WRITE_WAIT_MS, Session
    from zaim_tool.zaim_web import BrowserClient

    @contextmanager
    def opener():
        settings = load_settings()
        with sync_playwright() as p:
            browser = zb.launch(p, headless=headless)
            try:
                page = zb.new_context(browser).new_page()
                zb.ensure_login(page, settings, interactive=not headless)
                yield Session(BrowserClient(page), lambda: page.wait_for_timeout(WRITE_WAIT_MS))
            finally:
                browser.close()

    return opener


def cmd_classify(args: argparse.Namespace) -> int:
    from zaim_tool import ai_judge
    from zaim_tool.classify import STATUS_TEXT, month_cost_jpy, run_dry
    from zaim_tool.rules import GUIDELINES_PATH, RULES_PATH

    marked = None
    if args.from_csv:
        from pathlib import Path

        from zaim_tool.classify import read_marked_csv

        if args.dry_run or args.mode != "full":
            print("--from-csv は、--mode full と一緒に、--dry-run を付けずに使ってください。")
            return 2
        try:
            marked = read_marked_csv(Path(args.from_csv))
        except (OSError, ValueError) as e:
            print(f"CSV を読めませんでした: {e}")
            return 2
        if not marked:
            print("「書き込む」の列に印（1 など）が付いた行がありません。書き込む明細に印を付けてください。")
            return 1
    elif not args.dry_run and args.mode == "full":
        print("全件チェックは、まず --dry-run で結果の CSV を作り、書き込む明細の「書き込む」の列に 1 を入れてから、"
              "--from-csv <CSV> で書き込みます。")
        return 2
    conn = _open_db()
    if conn is None:
        return 1
    try:
        rules = _load_rules(conn)
        if rules is None:
            return 1
        judge_ai = None
        # CSV の印で書き込むときは、Claude に送らない（試しのときの判定を使い回す。費用はかからない）
        if not args.no_ai and marked is None:
            judge_ai = _make_claude_judge(conn)
            if judge_ai is None:
                print("Claude を使わずにルールだけで試すには、--no-ai を付けてください。")
                return 1
        spent = month_cost_jpy(conn, date.today().strftime("%Y-%m"))

        def confirm(count: int, yen: float) -> bool:
            """Claude に送る前の確認。全件チェックでは必ず、週次では月の目安を超えそうなときだけ聞く。"""
            print(f"Claude で判定する明細: {count} 件（費用の見込み 約 {yen:.1f} 円。今月の分類で使った費用 約 {spent:.1f} 円）")
            over = spent + yen > ai_judge.MONTHLY_BUDGET_JPY
            if over:
                print(f"注意: 今月の費用が、目安の {ai_judge.MONTHLY_BUDGET_JPY} 円を超える見込みです。")
            if args.yes or (args.mode == "weekly" and not over):
                return True
            return input("Claude で判定しますか？ (y/N): ").strip().lower() == "y"

        rules_text = RULES_PATH.read_text(encoding="utf-8") if RULES_PATH.exists() else ""
        guidelines = GUIDELINES_PATH.read_text(encoding="utf-8") if GUIDELINES_PATH.exists() else ""
        try:
            if args.dry_run:
                summary, path, run_id = run_dry(
                    conn, rules, args.mode, SYNC_START.isoformat(), judge_ai, rules_text, guidelines,
                    rejudge=args.rejudge, confirm=confirm,
                )
            else:
                summary, path, run_id = _classify_write(conn, rules, args, judge_ai, rules_text, guidelines,
                                                        confirm, marked)
        except Exception as e:  # API の失敗など。判定済みの分は記録してある
            import anthropic

            if not isinstance(e, anthropic.APIError):
                raise
            print(f"Claude の呼び出しに失敗しました（{type(e).__name__}）。判定できた分は記録してあり、次の実行で使い回します。")
            return 1
        if run_id is None:
            return 1
    finally:
        conn.close()
    mode_text = "週次（未分類・その他 / その他だけ）" if args.mode == "weekly" else "全件チェック"
    if args.dry_run:
        print(f"分類の試し（{mode_text}、実行番号 {run_id}）: 対象 {summary['targets']} 件。Zaim には書き込んでいません。")
    else:
        print(f"分類（{mode_text}、実行番号 {run_id}）: 対象 {summary['targets']} 件。")
    for key, text in STATUS_TEXT.items():
        if summary[key] or key != "no_rule":
            print(f"  {text}: {summary[key]} 件")
    if summary["by_rule"]:
        print("ルールごと（変える / 今と同じ）:")
        for rule_id, c in summary["by_rule"].items():
            print(f"  {rule_id}: {c.get('change', 0)} / {c.get('same', 0)}")
    ai = summary["ai"]
    if summary.get("claude"):
        c = summary["claude"]
        print(f"Claude の判定: 変える {c.get('change', 0)}、今と同じ {c.get('same', 0)}、"
              f"確認待ち {c.get('pending', 0)}、判定できなかった {c.get('error', 0)}"
              f"（うち前回の判定の使い回し {ai['reused']} 件）")
    if ai.get("skipped"):
        print("ルールで決まらなかった明細は、Claude で判定していません。")
    if "usage" in summary and summary["usage"]["requests"]:
        u = summary["usage"]
        print(f"Claude の使用量: {u['requests']} 回、入力 {u['input_tokens']}・出力 {u['output_tokens']}・"
              f"キャッシュ読み込み {u['cache_read_tokens']} トークン、費用 約 {u['cost_jpy']:.2f} 円")
    if "write" in summary:
        w = summary["write"]
        print(f"Zaim への書き込み: 書き換えた {w.get('written', 0)} 件、"
              f"前回の同期のあとに変わっていたため飛ばした {w.get('skipped_changed', 0)} 件、"
              f"以前に書き換えたため除いた {w['skipped_previous']} 件、上限を超えて次回に回した {w['over_limit']} 件")
        if "marked" in w:
            print(f"CSV で印を付けた明細: {w['marked']} 件（うち、状況が変わっていたため書き込まなかった {w['skipped_marked']} 件）")
        if w["over_limit"] and "marked" in w:
            print("残りは、同じ CSV でもう一度実行すると書き込みます（書き換えた明細は飛ばします）。")
        if w["targets"] and not w["confirmed"]:
            print("書き込みはしませんでした。")
        if w.get("written"):
            print(f"取り消すには: python -m zaim_tool undo --run {run_id}")
    print(f"結果の一覧: {path}")
    print("（家計のデータが入っているので、外には出さないでください）")
    if args.dry_run and args.mode == "full" and summary.get("change"):
        print("書き込むには、この CSV の「書き込む」の列に、書き込む明細だけ 1 を入れて保存し、次を実行してください:")
        print(f"  python -m zaim_tool classify --mode full --from-csv \"{path}\"")
    return 0


def _classify_write(conn, rules, args, judge_ai, rules_text, guidelines, confirm, marked=None):
    """classify の書き込み（dry-run ではないとき）。戻り値は (要約, CSV, 実行番号)。止めたときは実行番号が None。"""
    from zaim_tool import browser as zb
    from zaim_tool.apply import MAX_WRITES, WriteStopped, iter_judgment_lines, run_apply
    from zaim_tool.rules import genre_lookup
    from zaim_tool.zaim_web import ZaimWebError

    names = {gid: key for key, gid in genre_lookup(conn).items()}

    def confirm_write(targets, previous) -> bool:
        print()
        print(f"Zaim のジャンルを書き換える明細: {len(targets)} 件"
              + (f"（1回の上限 {MAX_WRITES} 件。残りは次回）" if len(targets) >= MAX_WRITES else ""))
        for line in iter_judgment_lines(targets, names):
            print(line)
        if previous:
            print(f"（以前にツールが書き換えた明細 {previous} 件は、書き換えません）")
        if args.yes:
            return True
        return input("書き込みますか？ (y/N): ").strip().lower() == "y"

    try:
        summary, path, run_id = run_apply(
            conn, rules, args.mode, SYNC_START, _zaim_session(args.headless), confirm_write,
            judge_ai, rules_text, guidelines, rejudge=args.rejudge, confirm=confirm, marked=marked,
        )
    except WriteStopped as e:
        run = conn.execute("SELECT id FROM runs WHERE kind = 'classify' ORDER BY id DESC LIMIT 1").fetchone()
        print(f"書き込みを途中で止めました（実行番号 {run['id']}）: {e}")
        print(f"ここまでに書き換えた分を取り消すには: python -m zaim_tool undo --run {run['id']}")
        return {}, "", None
    except (ConfigError, zb.LoginError, ZaimWebError) as e:
        print(f"Zaim に書き込めませんでした: {e}")
        print("書き換えた分があれば、python -m zaim_tool undo --run <実行番号> で取り消せます。")
        return {}, "", None
    return summary, path, run_id


def cmd_undo(args: argparse.Namespace) -> int:
    from zaim_tool import browser as zb
    from zaim_tool.apply import MAX_WRITES, WriteStopped, run_undo, undo_targets
    from zaim_tool.zaim_web import ZaimWebError

    conn = _open_db()
    if conn is None:
        return 1
    try:
        changes = undo_targets(conn, run_id=args.run, change_id=args.change)
        target_text = f"run {args.run}" if args.run is not None else f"change {args.change}"
        if not changes:
            print(f"取り消せる書き換えがありません（{target_text}）。確かめが済んだ書き換えだけを取り消せます。")
            return 1
        print(f"取り消す書き換え: {len(changes)} 件（{target_text}）"
              + (f"。1回の上限 {MAX_WRITES} 件のため、残りはもう一度実行してください" if len(changes) > MAX_WRITES else ""))
        print("今のジャンルがツールの付けたジャンルのままのものだけを、元のジャンルに戻します。")
        if not args.yes and input("取り消しますか？ (y/N): ").strip().lower() != "y":
            print("取り消しませんでした。")
            return 0
        try:
            summary, run_id = run_undo(conn, changes, SYNC_START, _zaim_session(args.headless), target_text)
        except WriteStopped as e:
            print(f"取り消しを途中で止めました: {e}")
            return 1
        except (ConfigError, zb.LoginError, ZaimWebError) as e:
            print(f"取り消せませんでした: {e}")
            return 1
    finally:
        conn.close()
    print(f"取り消しました（実行番号 {run_id}）: 戻した {summary.get('undone', 0)} 件、"
          f"すでに元のジャンルだった {summary.get('already', 0)} 件、人が直していたため飛ばした {summary.get('skipped_changed', 0)} 件、"
          f"画面で選べないジャンルのため飛ばした {summary.get('skipped_unknown', 0)} 件")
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


def cmd_weekly(args: argparse.Namespace) -> int:
    from zaim_tool.weekly import run_weekly

    return run_weekly(notify=not args.no_notify, refresh=not args.no_refresh)


def cmd_schedule(args: argparse.Namespace) -> int:
    from zaim_tool import schedule
    from zaim_tool.notify import show_toast

    if args.action == "notify-test":
        ok = show_toast("Zaim のツールの通知のテスト", ["この通知が見えていれば、週次の実行の結果も通知で届きます"])
        print("通知を出しました。画面の右下を確かめてください。" if ok else "通知を出せませんでした。")
        return 0 if ok else 1
    func = {"install": schedule.install, "remove": schedule.remove, "status": schedule.status, "run": schedule.run_now}
    ok, text = func[args.action]()
    if text:
        print(text)
    if args.action == "install" and ok:
        print(f"毎週日曜 {schedule.START_TIME[:5]} に、python -m zaim_tool weekly を実行するように登録しました"
              f"（タスク名: {schedule.TASK_NAME}）。")
        print("その時刻に PC が切れていたら、次に起動したときに実行します。ログオンしているときだけ動きます。")
    if not ok and args.action in ("status", "remove", "run"):
        print("タスクが登録されていない可能性があります。python -m zaim_tool schedule install で登録してください。")
    return 0 if ok else 1


def cmd_app(args: argparse.Namespace) -> int:
    from zaim_tool import app

    if args.shortcut:
        ok, text = app.create_shortcut()
        print(f"デスクトップにショートカットを作りました: {text}" if ok else f"ショートカットを作れませんでした: {text}")
        return 0 if ok else 1
    return app.run_app(port=args.port, open_browser=not args.no_browser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m zaim_tool", description="Zaim 家計分析・自動分類ツール")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync", help="Zaim の明細を取得して DB に保存する")
    group = p_sync.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help=f"{SYNC_START:%Y-%m} から今月までを取得する（初回用）")
    group.add_argument("--from", dest="from_month", metavar="YYYY-MM", help="指定した月から今月までを取得する")
    p_sync.add_argument("--headless", action="store_true", help="ブラウザの画面を表示しない")
    p_sync.add_argument("--refresh", action="store_true",
                        help="同期の前に、連携サービスの「データを更新する」を押し、取り込みが終わるのを待つ")
    p_sync.set_defaults(func=cmd_sync)

    p_report = sub.add_parser("report", help="DB から分析用の HTML レポートを作る")
    p_report.add_argument("--open", action="store_true", help="作った後に、ブラウザで開く")
    p_report.add_argument("--output", metavar="PATH", help=f"出力先（既定: {REPORT_PATH.relative_to(REPORT_PATH.parents[1])}）")
    p_report.set_defaults(func=cmd_report)

    p_cls = sub.add_parser("classify", help="支出をルールと Claude で分類し、Zaim に書き込む")
    p_cls.add_argument("--mode", choices=("weekly", "full"), default="weekly",
                       help="weekly: 未分類・その他 / その他だけ（既定） / full: すべての支出")
    p_cls.add_argument("--dry-run", action="store_true", help="Zaim に書き込まず、判定の結果だけを出す")
    p_cls.add_argument("--no-ai", action="store_true", help="Claude を使わず、ルールだけで判定する")
    p_cls.add_argument("--rejudge", action="store_true", help="前回の Claude の判定を使い回さず、判定し直す")
    p_cls.add_argument("--yes", action="store_true", help="Claude に送る前と、Zaim に書き込む前の確認を省く")
    p_cls.add_argument("--headless", action="store_true", help="ブラウザの画面を表示しない（書き込むとき）")
    p_cls.add_argument("--from-csv", metavar="CSV",
                       help="全件チェックで、--dry-run の結果の CSV の「書き込む」に印を付けた明細だけを書き込む")
    p_cls.set_defaults(func=cmd_classify)

    p_undo = sub.add_parser("undo", help="classify の書き換えを取り消す")
    target = p_undo.add_mutually_exclusive_group(required=True)
    target.add_argument("--run", type=int, metavar="実行番号", help="その実行の書き換えをすべて取り消す")
    target.add_argument("--change", type=int, metavar="記録の番号", help="1件の書き換えだけを取り消す")
    p_undo.add_argument("--yes", action="store_true", help="取り消す前の確認を省く")
    p_undo.add_argument("--headless", action="store_true", help="ブラウザの画面を表示しない")
    p_undo.set_defaults(func=cmd_undo)

    p_rules = sub.add_parser("rules", help="ルールの確認・下書き・ジャンルの一覧")
    p_rules.add_argument("action", choices=("check", "draft", "genres"),
                         help="check: 誤りと当てはまる数を確かめる / draft: お店の履歴から下書きを作る / genres: ジャンルの一覧")
    p_rules.set_defaults(func=cmd_rules)

    p_weekly = sub.add_parser("weekly", help="週次の自動実行（同期 → 分類と書き込み → レポート → 通知）")
    p_weekly.add_argument("--no-notify", action="store_true", help="Windows の通知を出さない")
    p_weekly.add_argument("--no-refresh", action="store_true",
                          help="同期の前に、連携サービスの「データを更新する」を押さない")
    p_weekly.set_defaults(func=cmd_weekly)

    p_sched = sub.add_parser("schedule", help="週次の自動実行を、タスク スケジューラに登録する")
    p_sched.add_argument("action", choices=("install", "remove", "status", "run", "notify-test"),
                         help="install: 登録する / remove: 外す / status: 状態を見る / run: 今すぐ動かす / notify-test: 通知を試す")
    p_sched.set_defaults(func=cmd_schedule)

    from zaim_tool.app import DEFAULT_PORT

    p_app = sub.add_parser("app", help="ブラウザで開くアプリを起動する")
    p_app.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"待ち受ける番号（既定: {DEFAULT_PORT}）")
    p_app.add_argument("--no-browser", action="store_true", help="起動したときに、ブラウザを開かない")
    p_app.add_argument("--shortcut", action="store_true", help="デスクトップに、アプリを開くショートカットを作る")
    p_app.set_defaults(func=cmd_app)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
