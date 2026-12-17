# 設計

## 全体構成

```mermaid
flowchart LR
    CLI[cli.py<br/>python -m zaim_tool] --> S[sync.py]
    CLI --> R[report.py]
    CLI --> C[classify.py]
    CLI --> RU[rules.py]
    CLI --> AP[apply.py<br/>書き込み・取り消し]
    TS[(タスク スケジューラ<br/>毎週日曜 9:00)] --> WK[weekly.py] --> CLI
    BR[ブラウザ] --> APP[app.py<br/>127.0.0.1 のサーバー] --> J[jobs.py] -.別のプロセス.-> CLI
    APP --> LK[lock.py<br/>data/run.lock]
    WK --> LK
    WK --> N[notify.py<br/>Windows の通知]
    S --> RF[refresh.py<br/>データの更新]
    RF --> Z
    AP --> C
    AP --> W
    AP --> S
    S --> B[browser.py<br/>ログイン・ログイン状態]
    S --> W[zaim_web.py<br/>画面のデータの読み取り]
    B --> Z[(Zaim の Web 画面<br/>Playwright)]
    W --> Z
    S --> DB[(data/zaim.db<br/>SQLite)]
    R --> DB
    R --> H[output/report.html<br/>plotly]
    C --> DB
    C --> RU
    C --> A[ai_judge.py] --> CL[(Claude API)]
```

## ディレクトリ構成と各モジュールの責務

| パス | 責務 |
|---|---|
| `zaim_tool/cli.py` | コマンドの入口（`sync`、`report`、`classify`、`undo`、`rules`、`weekly`、`schedule`） |
| `zaim_tool/config.py` | `.env` の読み込みと、フォルダの場所・同期の範囲の定義 |
| `zaim_tool/browser.py` | くふうID でのログインと、ログイン状態（`data/session/state.json`）の保存・再利用 |
| `zaim_tool/zaim_web.py` | Zaim の画面が裏でやり取りするデータの読み取りと比較、画面の操作でのジャンルの書き換え。調査で分かった通信の一覧もここに書いてある |
| `zaim_tool/app.py`、`app_page.html` | ブラウザで開くアプリ（ショートカットは `pythonw.exe` で起動し、ターミナルの窓を出さない。そのときの出力は `data/logs/app.log`。標準の `http.server` で、127.0.0.1 だけで待ち受ける。合言葉と Host の確認、ホームの状態、分類の記録（`report.build_log` を使う）、レポートの表示、ボタンからのコマンドの起動） |
| `zaim_tool/jobs.py` | アプリのボタンから、コマンドを別のプロセスで動かす（アプリが `pythonw.exe` で動いていても、子は `python.exe` を窓なし（`CREATE_NO_WINDOW`）で動かす。出力を貯めて画面に渡す。「(y/N)」や「Enter」の確認を見つけて、画面の答えを入力に書く。同時に1つだけ） |
| `zaim_tool/lock.py` | Zaim とやり取りする処理を同時に1つにするためのロック（`data/run.lock` をファイルのロックでつかむ。プロセスが終われば OS が外す） |
| `zaim_tool/refresh.py` | 連携サービスの「データを更新する」を押し、取り込みが終わるのを待つ（週次の同期の前。`cli.py` の `sync` が、`refresh` の指定があるときに呼ぶ） |
| `zaim_tool/sync.py` | 同期の本体（月ごとの取得、追加・更新・削除の印、品目ごとの取得、履歴） |
| `zaim_tool/db.py` | DB の表の定義と版の管理 |
| `zaim_tool/report.py`、`report_template.html` | レポートの集計と HTML の生成（グラフは plotly.js。色は役割ごとの CSS 変数で定義し、ダークモードにも対応）。分類ログのタブは、`changes`（書き換えの記録）と `judgments`（Claude の判定）から作る |
| `zaim_tool/rules.py` | 分類のルールの読み込みと当てはめ |
| `zaim_tool/classify.py` | 分類の判定（対象・ルール・Claude）と dry-run、ルールの下書き |
| `zaim_tool/apply.py` | 判定の結果の Zaim への書き込みと、取り消し（`undo`） |
| `zaim_tool/ai_judge.py` | Claude での判定（プロンプト・答えの形・費用） |
| `zaim_tool/weekly.py` | 週次の自動実行（`sync`（データの更新つき）・`classify`・`report` のコマンドを順に呼び、出力を `data/logs/` に残し、結果を通知する） |
| `zaim_tool/notify.py` | Windows の通知（PowerShell から WinRT の通知の機能を呼ぶ） |
| `zaim_tool/schedule.py` | タスク スケジューラへの登録（タスクの定義の XML を作り、`schtasks` に渡す） |
| `zaim_tool/csv_inspect.py`、`html_mask.py`、`structure.py` | 検証用の部品（CSV の集計、画面の HTML の伏せ字、通信の中身から項目名と型だけを取り出す処理） |
| `tools/` | フェーズ0の検証スクリプトと、CSV との照合 |
| `rules/` | 分類のルールと方針 |
| `tests/` | unittest によるテスト |

## Zaim とのやり取り

すべてブラウザ操作（Playwright）で行う（[ADR 0002](adr/0002-browser-automation-instead-of-api.md)）。使っている通信（`zaim_web.py`）:

- 明細一覧: `GET /money/details?month=YYYYMM`（JSON。`items` に明細 ID 付きの明細が入る）
- 一覧の画面（`/money`）のスクリプトに、ジャンル・口座・お店の履歴が埋め込まれている
- 編集画面: `GET /money/<明細ID>/edit`（HTML。スクリプトに明細の元の値が埋め込まれている）
- 保存: 編集画面のフォームから `POST /receipts/<ID>`（`_method=PUT`。認証の値は `x-csrf-token` ヘッダー）
- データの更新（`refresh.py`）: 連携サービスの画面（`/online_accounts`）の「データを更新する」のボタン（フォーム `POST /online_accounts/renewal`。押すと確認のダイアログが出る）を、画面の操作で押す。口座は状態ごとのまとまり（見出し＋表）に並び、取り込み中の口座は「更新中」のまとまりに入る。そのまとまりが無くなるまで、画面を読み込み直して待つ。調べ方は `tools/explore_refresh.py`。

ジャンルの書き換えは、通信を自分で組み立てず、画面の操作で行う（一覧から編集画面を開き、品目のジャンルの選択欄で選び、保存ボタンを押す）。一覧は見えている行だけを画面に置く作り（仮想スクロール）なので、目的の行が出てくるまでスクロールして探す。ジャンルの選択肢は、カテゴリの見出しのあとにそのカテゴリのジャンルが並ぶ1段の一覧なので、見出しをたどって、指定のカテゴリの中の、名前がちょうど一致するジャンルを選ぶ（「その他」のように、同じ名前のジャンルが複数のカテゴリにあるため）。フェーズ0の検証（`tools/check_write.py`）で確かめた方法で、検証スクリプトも同じ関数を使う。

## データの流れ

### 同期
1. 保存したログイン状態でブラウザを開く（使えなければ、もう一度ログインする）。
2. 月ごとに、明細一覧の JSON を取得する（3秒間隔）。
3. 明細 ID ごとに DB と比べ、追加・更新・削除の印を付け、変わった項目を `money_events` に記録する。
4. 品目が複数ある明細は、編集画面から品目ごとのジャンルと金額を取得する。
5. 途中で失敗したら、DB の明細は変えず、`runs` に失敗を記録する。

### 分類（`--dry-run`）
```mermaid
sequenceDiagram
    participant C as classify.py
    participant RU as rules.py
    participant A as ai_judge.py
    participant DB as zaim.db
    C->>DB: 対象の支出を読む（weekly / full）
    C->>RU: ルールを priority の順に当てはめる
    C->>DB: 前回の判定（judgments）のうち、前提が同じものを使い回す
    C->>A: 残りを20件ずつ判定（費用を見積もり、必要なら確認）
    A-->>C: ジャンル・自信度・理由
    C->>DB: 判定と費用を記録
    C->>C: 結果を data/classify/ に CSV で保存
```

### 書き込み（`classify`、`--dry-run` なし）
```mermaid
sequenceDiagram
    participant AP as apply.py
    participant C as classify.py
    participant W as zaim_web.py
    participant DB as zaim.db
    AP->>C: dry-run と同じ判定（対象・ルール・Claude）
    opt 全件チェック（--from-csv）
        AP->>C: CSV の印の明細だけに絞る（試しのあとに変わったものは飛ばす）
    end
    AP->>DB: 以前に書き換えた明細（changes）を除く
    AP->>AP: 件数を見せて確認（--yes で省く）
    loop 1件ずつ（50件まで、3秒間隔）
        AP->>W: 一覧と編集画面から今の状態を取る（人が直していれば飛ばす）
        AP->>DB: 変更前の明細の全体を changes に保存して確定（planned）
        AP->>W: 画面の操作でジャンルを選んで保存（applied）
        AP->>W: 読み取って確かめる（verified。食い違えば元に戻して止める）
    end
    AP->>DB: 書き換えた月を同期する
```

取り消し（`undo`）も同じ形で、今のジャンルがツールの付けたジャンル（`changes.after_genre_id`）のままのものだけを、元のジャンル（`before_genre_id`）に戻す。

## DB の構成

`data/zaim.db`（SQLite。DB の版は 3）。

| 表 | 内容 |
|---|---|
| `runs` | 実行の履歴（`sync` / `classify` / `undo`、状態、結果の要約） |
| `money` | 明細（明細 ID ごと。`deleted_at` で削除の印） |
| `money_items` | 品目が複数ある明細の、品目ごとのジャンルと金額 |
| `money_events` | 明細の追加・更新・削除・復活の履歴（変わった項目の前後の値） |
| `categories`、`genres`、`accounts`、`places` | Zaim のカテゴリ・ジャンル・口座・お店の履歴 |
| `judgments` | Claude の判定（ジャンル、自信度、状態、判定の前提） |
| `changes` | Zaim への書き換えの記録（書き換える前の明細の全体、前後のジャンル、判定方法、状態: planned → applied → verified / failed → undone） |

## 外部依存

| 依存 | 用途 |
|---|---|
| Playwright（Chromium） | Zaim の Web 画面の操作 |
| plotly | レポートのグラフ（HTML に埋め込む。[ADR 0005](adr/0005-single-file-html-report.md)） |
| PyYAML | ルールの読み込み |
| anthropic | Claude API（分類） |
| python-dotenv | `.env` の読み込み |
| SQLite（標準ライブラリ） | 明細の蓄積（[ADR 0003](adr/0003-sqlite-with-change-history.md)） |
