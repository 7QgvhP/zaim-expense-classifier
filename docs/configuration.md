# 設定リファレンス

秘密情報の実際の値は書かない。雛形は `.env.example` を参照する。

## 環境変数

`.env` に書く。

リポジトリの直下の `.env` を読み込む（`python-dotenv`、既存の環境変数より優先）。

| 名前 | 説明 | 型 | デフォルト値 | 必須 |
|---|---|---|---|---|
| `ZAIM_EMAIL` | Zaim（くふうID）のログインのメールアドレス | 文字列 | なし | 自動ログインする場合は、はい |
| `ZAIM_PASSWORD` | Zaim（くふうID）のログインのパスワード | 文字列 | なし | 同上 |
| `ANTHROPIC_API_KEY` | Claude API のキー（分類で Claude を使う場合） | 文字列 | なし | `classify` で Claude を使う場合は、はい |

## 設定ファイル

### `rules/rules.yaml`
分類のルールの一覧（YAML のリスト）。`priority` の小さい順に当てはめる（同じなら書いた順）。

| 名前 | 説明 | 型 | デフォルト値 | 必須 |
|---|---|---|---|---|
| `id` | ルールの名前（重複しない） | 文字列 | なし | はい |
| `match` | 条件。1つ、またはリスト（すべて満たすときだけ当てはめる） | オブジェクト／リスト | なし | はい |
| `match.field` | `store`（お店）/ `item`（品目）/ `memo`（メモ）/ `account`（支払元の口座）/ `amount`（金額） | 文字列 | なし | はい |
| `match.contains` / `equals` / `regex` | 文字の条件（含む・等しい・正規表現）。全角・半角、大文字・小文字の違いは無視する | 文字列 | なし | 文字の項目では、いずれか1つ |
| `match.min` / `max` | 金額の条件（以上・以下） | 数値 | なし | 金額では、いずれか |
| `category` | Zaim のカテゴリ名 | 文字列 | なし | はい |
| `subcategory` | Zaim のジャンル名 | 文字列 | なし | はい |
| `priority` | 小さいほど先に当てはめる | 整数 | `100` | いいえ |

カテゴリ名とジャンル名は `python -m zaim_tool rules genres` で一覧を表示できる。書いたら `rules check` で確かめる。

### `rules/guidelines.md`
ルールにしにくい分類の方針を、自然な文章で書く。Claude が判定のときに読む。

## コマンドラインオプション

`python -m zaim_tool <コマンド> [オプション]`

| コマンド | オプション | 説明 | 型 | デフォルト値 | 必須 |
|---|---|---|---|---|---|
| （共通） | `--version` | バージョンを表示する | — | — | いいえ |
| `sync` | `--all` | 2025-01 から今月までを取得する（`--from` と同時に使えない） | フラグ | オフ | いいえ |
| `sync` | `--from YYYY-MM` | 指定した月から今月までを取得する | 文字列 | なし（今月と前の月） | いいえ |
| `sync` | `--headless` | ブラウザの画面を表示しない | フラグ | オフ | いいえ |
| `sync` | `--refresh` | 同期の前に、連携サービスの「データを更新する」を押し、取り込みが終わるのを待つ | フラグ | オフ | いいえ |
| `report` | `--open` | 作った後に、ブラウザで開く | フラグ | オフ | いいえ |
| `report` | `--output PATH` | 出力先 | パス | `output/report.html` | いいえ |
| `classify` | `--mode` | `weekly`（「未分類」「その他 / その他」だけ）または `full`（すべての支出） | 文字列 | `weekly` | いいえ |
| `classify` | `--dry-run` | Zaim に書き込まず、判定の結果だけを出す | フラグ | オフ | 全件チェック（`--mode full`）では、`--from-csv` が無ければ、はい |
| `classify` | `--from-csv CSV` | 全件チェックで、試しの CSV の「書き込む」に印を付けた明細だけを書き込む（Claude には送らない）。`--mode full` で、`--dry-run` なしのときだけ | パス | なし | いいえ |
| `classify` | `--no-ai` | Claude を使わず、ルールだけで判定する | フラグ | オフ | いいえ |
| `classify` | `--rejudge` | 前回の Claude の判定を使い回さず、判定し直す | フラグ | オフ | いいえ |
| `classify` | `--yes` | Claude に送る前と、Zaim に書き込む前の確認を省く | フラグ | オフ | いいえ |
| `classify` | `--headless` | 書き込むときに、ブラウザの画面を表示しない | フラグ | オフ | いいえ |
| `undo` | `--run 実行番号` / `--change 記録の番号` | その実行の書き換えをすべて / 1件だけ取り消す（どちらか1つ） | 整数 | なし | はい |
| `undo` | `--yes` | 取り消す前の確認を省く | フラグ | オフ | いいえ |
| `undo` | `--headless` | ブラウザの画面を表示しない | フラグ | オフ | いいえ |
| `rules` | `check` / `draft` / `genres` | ルールの確認 / 下書きの作成 / ジャンルの一覧 | 文字列（位置引数） | なし | はい |
| `weekly` | `--no-notify` | Windows の通知を出さない | フラグ | オフ | いいえ |
| `weekly` | `--no-refresh` | 同期の前に、連携サービスの「データを更新する」を押さない | フラグ | オフ | いいえ |
| `app` | `--port 番号` | アプリが待ち受ける番号 | 整数 | `8765` | いいえ |
| `app` | `--no-browser` | 起動したときに、ブラウザを開かない | フラグ | オフ | いいえ |
| `app` | `--shortcut` | デスクトップに、アプリを開くショートカットを作る（アプリは起動しない） | フラグ | オフ | いいえ |
| `schedule` | `install` / `remove` / `status` / `run` / `notify-test` | タスクの登録 / 削除 / 状態 / 今すぐ実行 / 通知の試し | 文字列（位置引数） | なし | はい |

検証用のスクリプト（`python -m tools.<名前>`）のオプションは、[usage.md](usage.md#フェーズ0の検証手順) を参照。

## コード内の定数

| 名前 | 場所 | 説明 | 値 |
|---|---|---|---|
| `SYNC_START` | `zaim_tool/config.py` | 同期の対象の始まり | `2025-01-01` |
| `WEEKLY_MONTHS` | `zaim_tool/config.py` | 週次の同期で取り直す月の数（今月を含む） | `2` |
| `MODEL` / `EFFORT` | `zaim_tool/ai_judge.py` | Claude のモデルと effort | `claude-haiku-5-5` / `low` |
| `BATCH_SIZE` | `zaim_tool/ai_judge.py` | 1回に送る明細の数 | `20` |
| `CONFIDENCE_THRESHOLD` | `zaim_tool/ai_judge.py` | これ未満は確認待ち | `0.7` |
| `MONTHLY_BUDGET_JPY` | `zaim_tool/ai_judge.py` | 月の費用の目安（円） | `300` |
| `USD_JPY` | `zaim_tool/ai_judge.py` | 費用を円で示すための換算 | `155` |
| `UNSORTED_LABEL` / `CATCHALL_GENRE` | `zaim_tool/classify.py` | 週次で対象にするジャンル（「未分類」はカテゴリによらない） | `"未分類"` / `("その他", "その他")` |
| `MARK_COLUMN` / `MARK_YES` | `zaim_tool/classify.py` | 結果の CSV で書き込む明細に印を付ける列と、印として受け付ける値 | `書き込む` / `1`・`y`・`yes`・`o`・`○`・`◯`・`はい` |
| `PROTECTED_GENRES` | `zaim_tool/classify.py` | 全件チェックでも変えないジャンル | `交際`・`自己投資`（娯楽）、`仕事`（その他） |
| `MAX_WRITES` | `zaim_tool/apply.py` | 1回の実行で書き込む（取り消す）件数の上限 | `50` |
| `WRITE_WAIT_MS` | `zaim_tool/apply.py` | 書き込み1件ごとにあける間隔（ミリ秒） | `3000` |
| `DRAFT_MIN_COUNT` / `DRAFT_MIN_SHARE` | `zaim_tool/classify.py` | ルールの下書きにする条件 | `3` / `0.8` |
| `SUSPICIOUS_MIN` / `SUSPICIOUS_RATIO` | `zaim_tool/sync.py` | 削除の印を付けない条件（件数・割合） | `5` / `0.5` |
| `TASK_NAME` | `zaim_tool/schedule.py` | タスク スケジューラのタスク名 | `zaim-expense-classifier-weekly` |
| `DAY_OF_WEEK` / `START_TIME` | `zaim_tool/schedule.py` | 週次の自動実行の曜日と時刻（変えたら `schedule install` をやり直す） | `Sunday` / `09:00:00` |
| `TIME_LIMIT` | `zaim_tool/schedule.py` | 1回の実行の時間の上限 | `PT2H`（2時間） |
| `REFRESH_TIMEOUT_S` / `REFRESH_POLL_S` | `zaim_tool/refresh.py` | 週次のデータの更新で、取り込みの終わりを待つ長さの上限と、状態を確かめる間隔（秒） | `900`（15分） / `30` |
| `UPDATING_TITLE` / `MANUAL_TITLES` | `zaim_tool/refresh.py` | 連携サービスの画面の、取り込み中のまとまりの見出しと、自分で更新が必要なまとまりの見出し | `更新中` / `自分で更新`・`更新再開の操作待ち` |
| `DEFAULT_PORT` | `zaim_tool/app.py` | アプリが待ち受ける番号の既定 | `8765` |
| `APP_LOG_PATH` | `zaim_tool/app.py` | 窓を出さずに（`pythonw.exe` で）動かしたアプリの出力の記録 | `data/logs/app.log` |
| `WEEKLY_CACHE_S` | `zaim_tool/app.py` | ホームに出す週次のタスクの状態を、タスク スケジューラから読み直す間隔（秒） | `60` |
| `ACTIONS` | `zaim_tool/app.py` | アプリのボタンから動かせるコマンド | 同期（`refresh_sync`・`sync`）、`report`、分類（`classify_dry`・`classify_write`）、取り消し（`undo_run`・`undo_change`）、ルール（`rules_check`・`rules_draft`・`rules_genres`）、週次（`schedule_install`・`schedule_remove`・`schedule_run`・`notify_test`） |
| `LOCK_PATH` | `zaim_tool/lock.py` | アプリと週次が重ならないための印のファイル | `data/run.lock` |
| `LOCK_WAIT_S` / `LOCK_POLL_S` | `zaim_tool/weekly.py` | 週次が、アプリの処理の終わりを待つ長さの上限と、確かめる間隔（秒） | `1800`（30分） / `10` |
| `MAX_OUTPUT` | `zaim_tool/jobs.py` | アプリのログの欄に残す出力の上限（文字） | `400000` |
| `LOG_DIR` / `KEEP_LOGS` | `zaim_tool/weekly.py` | 週次の実行の記録の場所と、残す数 | `data/logs` / `30` |
