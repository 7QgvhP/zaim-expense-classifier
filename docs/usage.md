# 使用方法

コマンドは PowerShell で、リポジトリのフォルダから実行する。仮想環境を有効にしない場合は、`python` を `.venv\Scripts\python` に読み替える。

## 前提条件

- Windows、Python 3.12。
- Zaim のアカウント（ログインのメールアドレスとパスワード）。
- 分類で Claude を使う場合は、Anthropic の API キー。

## インストール

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium
Copy-Item .env.example .env
```

`.env` に認証情報を書く（項目は [configuration.md](configuration.md#環境変数)）。`.env` はコミットされない。人に見せない。

## 基本的な使い方

### 明細を同期する

```powershell
python -m zaim_tool sync --all            # 初回: 2025-01 から今月まで
python -m zaim_tool sync                  # 週次: 今月と前の月
python -m zaim_tool sync --from 2026-04   # 指定した月から今月まで
```

v1.6.0 より前に同期した DB では、`sync --all` をもう一度実行すると、品目が複数ある明細の品目ごとのジャンルと金額を取得する。

### レポートを見る

```powershell
python -m zaim_tool report --open   # output/report.html を作り、ブラウザで開く
```

レポートには家計のデータが入っている。人に送ったり、公開したりしない。

「分類ログ」のタブでは、Claude が判断を保留した明細（確認待ち）と、分類で書き換えた明細の記録を見られる。確認待ちの明細は、Zaim の画面で手で分類する。書き換えを取り消すときは、表の「実行」の番号を `undo --run` に渡す。

### 支出を分類する

```powershell
python -m zaim_tool rules genres                    # Zaim のカテゴリとジャンルの一覧
python -m zaim_tool rules draft                     # お店の履歴から、ルールの下書きを作る
python -m zaim_tool rules check                     # ルールの誤りと、当てはまる支出の数
python -m zaim_tool classify --dry-run              # 週次: 「未分類」「その他 / その他」の支出を判定（書き込まない）
python -m zaim_tool classify --mode full --dry-run  # 全件チェック（書き込まない）
python -m zaim_tool classify --dry-run --no-ai      # Claude を使わず、ルールだけで判定
python -m zaim_tool classify                        # 週次: 判定して、Zaim に書き込む（書き込む前に確認する）
python -m zaim_tool classify --mode full --from-csv data\classify\<日時>_full_dryrun.csv
                                                    # 全件チェック: CSV で印を付けた明細だけを書き込む
python -m zaim_tool undo --run 12                   # 実行番号 12 の書き換えを取り消す
python -m zaim_tool undo --change 345               # 1件の書き換えだけを取り消す
```

- 書き込む前に `sync` で最新の明細を取り込んでおく。書き込む直前にも、前回の同期のあとに人が直していないかを確かめる。
- 書き込みのあとに表示される実行番号で、`undo --run` で取り消せる。取り消せるのは、今のジャンルがツールの付けたジャンルのままの明細だけ。
- 書き込みが途中で止まったときは、表示された理由を確かめる。止まった明細は、元に戻すことを1回試している。戻せなかったときは、表示されたジャンルに Zaim の画面で戻す。
- 初めて書き込むときは、まず対象が1件だけのときに試し、Zaim の画面で結果を確かめるとよい。
- 「一覧の中に見つかりませんでした」で止まるときは、`python -m tools.check_list --month YYYYMM --id 明細の番号` で、一覧の画面で行を探せるかを調べる（読み取るだけ。結果は `data/phase0/check_list.txt` に保存され、値を含まないので共有してかまわない）。

### 全件チェックで書き込む

すでに付いているジャンルも含めて見直し、選んだ明細だけを書き換える。

1. `python -m zaim_tool sync` で最新の明細を取り込む。
2. `python -m zaim_tool classify --mode full --dry-run` で判定する。Claude に送る前に、件数と費用の見込みを見て確認する。
3. 表示された CSV を Excel で開き、判定が「変える」の行を見る。書き換えてよい明細だけ、先頭の「書き込む」の列に `1` を入れて保存する。
4. 最後に表示された `python -m zaim_tool classify --mode full --from-csv "<CSV>"` を実行する。件数とジャンルの変わり方を見て、`y` で書き込む。
5. 50件を超えたときは、同じコマンドをもう一度実行する。

- 印を付けてから時間がたち、同期やルールの変更で状況が変わった明細は、書き込まずに理由が表示される。必要なら、2. からやり直す。
- 取り消しは、週次と同じく `undo --run <実行番号>`。

- `rules draft` の下書き（`rules/rules.draft.yaml`）は Git に入れない。確かめて、使うものだけを `rules/rules.yaml` に写す。
- ルールにしにくい分類の方針は、`rules/guidelines.md` に文章で書く（Claude が判定のときに読む）。
- 結果の一覧（`data/classify/` の CSV）は家計のデータを含むので、Git に入れない。開発で Claude が読むのは構わない（範囲は `CLAUDE.md`）。

### 週次の分類を自動で動かす

```powershell
python -m zaim_tool schedule notify-test   # 通知が出るかを試す
python -m zaim_tool schedule install       # 毎週日曜 9:00 に weekly を動かすように登録する
python -m zaim_tool schedule status        # 次の実行日時と、前回の結果
python -m zaim_tool schedule run           # 登録したタスクを、今すぐ動かす（動作の確認）
python -m zaim_tool schedule remove        # 登録を外す
python -m zaim_tool weekly                 # 週次の実行を、この場で動かす（タスクが動かすのと同じ）
```

- `weekly` は、データの更新 → 同期 → 分類と書き込み（確認なし）→ レポート → 通知、の順に動く。ブラウザの画面は出ない。
- データの更新では、Zaim の連携サービスの「データを更新する」を押し、銀行・カードからの取り込みが終わるのを待つ（最長15分。ふだんは数分）。押さずに同期だけ行うときは `weekly --no-refresh`。
- 通知に「自分で更新が必要な口座 N 件」と出たら、自動取得に対応していない口座がある。Zaim の連携サービスの画面で、その口座を自分で更新する。
- 終わると、画面の右下に通知が出る。押すとレポートが開く。確認待ちがあれば、レポートの「分類ログ」で見て、Zaim の画面で手で分類する。
- 書き換えを取り消すときは、レポートの「分類ログ」の「実行」の番号を `undo --run` に渡す。
- 失敗の詳細は `data/logs/weekly-日時.log` にある。ログインで止まったときは、`python -m zaim_tool sync` を画面ありで実行して、ログインし直す。
- 登録は `.venv` の Python の場所と、このフォルダの場所を使う。フォルダを移したら、`schedule install` をやり直す。

## ユースケース別の手順

### 同期の結果を、Zaim の CSV と照らし合わせる

初回の同期の後に、Zaim から書き出した CSV（`python -m tools.check_csv` で取得したもの）と、月ごと・種別ごとに、件数と金額の合計を比べる。

```powershell
python -m tools.compare_csv
```

- CSV は品目ごとに1行で、明細一覧は1つのレシートを1件にまとめるため、DB 側は「1 ＋ ほかの品目の数」で数える。
- 残高調整は Zaim の明細一覧に含まれないため、比べずに件数だけを表示する。
- 結果は `data/phase0/compare_csv.txt` に保存される。件数と「一致・違う」だけで、金額そのものは含まないので、共有してかまわない。

### フェーズ0の検証手順

Zaim API は 2026-12-07 に提供が終わる（[お知らせ](https://content.zaim.net/notices/show/2280)）。このツールはブラウザ操作だけで Zaim からデータを取得し、カテゴリを書き換える。フェーズ0では、それができるかを確かめた。以下は、その検証スクリプトの手順。

1. **自動ログインを確かめる**: `python -m tools.check_login`。`.env` のメール・パスワードで、くふうID の画面からログインを試す。CAPTCHA や追加認証が出たら表示し、手動でのログインに切り替えられる。ログイン状態は `data/session/state.json` に保存され、再利用できるかも確かめる。自分の手でログインする場合は `--manual`。以降のスクリプトは、保存したログイン状態を使う。
2. **CSV を書き出せるかを確かめる**: `python -m tools.check_csv`。画面から CSV のダウンロードの入口を探して試す。見つからない場合は、開いたブラウザで自分でダウンロードすれば受け取る（最初から手で行う場合は `--manual`）。CSV の列、件数、支払元ごとの件数を表示する。自動取得の口座（銀行・クレカ）の明細と、明細 ID の列があるかを確認する。
3. **画面の構造を保存する**: `python -m tools.explore_pages`。明細一覧の画面を保存したあと、ブラウザで支出の明細を1件開くよう案内する（保存は押さない）。編集画面と、カテゴリの選択を開いた状態も保存する。保存先は `data/phase0/structure/`。
   - `*.masked.html`: 店名・金額・メモ・ID などを伏せ字にした HTML
   - `*.png`: 画面の画像。個人データが写っているので共有しない
4. **裏の通信を記録する**: `python -m tools.explore_network`。案内に従って、明細一覧を前の月に切り替え、支出の明細を1件開いてジャンルの選択欄を開いて閉じる（保存はしない）。この実行では Zaim のデータは変わらない。カテゴリの保存の通信も記録するときは `--with-save` を付け、カテゴリを変えて保存し、元に戻して保存する（元のカテゴリを覚えておき、最後に Zaim の画面で戻っているかを確認する）。記録は `data/phase0/network/*.txt`（URL の数字・日本語は伏せ、データは型と形だけ、ヘッダーは名前だけを残すので、共有してかまわない）。
5. **ジャンルを書き換えて、元に戻せるかを確かめる**: `python -m tools.check_write`。今月と前の月の明細（支出で、品目が1つのもの）から1件選び、同じカテゴリの別のジャンルに変えて保存し、ジャンルだけが変わったことを確かめてから、元に戻す。最後に、その月の明細一覧が試験の前と同じかを確かめる。
   - 書き換えは、人と同じように、編集画面のジャンルの選択欄と保存ボタンで行う。
   - 変更前の値は `data/phase0/write_test/*_before.json` に保存される（共有しない）。途中で止まった場合は、ここにある元のジャンル（`original_genre`）に、Zaim の画面で戻す。
   - 確認の結果は `data/phase0/write_test/report.txt`（値は含まないので共有してかまわない）。
6. **「データを更新する」を調べる**: `python -m tools.explore_refresh`。ホーム・口座・連携サービスの画面で、更新のボタンの場所を調べる（押さない）。結果は `data/phase0/refresh/report.txt`。`--press` を付けると、実際に押して、そのあとの状態（まとまりの見出し、口座の数、最終更新の形）を10分間（`--watch 分` で変える）記録する。銀行・カードからの取り込みを頼むだけで、明細は変えない。結果は `data/phase0/refresh/press.txt`（口座の名前は含まず、数字は伏せる）。
7. **結果を共有する**: 各スクリプトが画面に出した結果、`data/phase0/structure/*.masked.html`、`data/phase0/network/*.txt`、`data/phase0/write_test/report.txt` を、中身を見てから共有する。それ以外の `data/` の中身や `.env` は共有しない。

ログイン状態を使うスクリプトは、`--manual-login` で、手動でのログインに切り替えられる（`check_csv`、`check_write`、`explore_network`、`explore_pages`、`explore_refresh`）。

## よくあるエラーと対処

| 症状 | 原因と対処 |
|---|---|
| 「.env に次の値を設定してください: …」 | 表示された項目を `.env` に記入する |
| ログインで止まる、CAPTCHA や追加認証が出る | 画面の案内に従って手動でログインする（`--headless` では手動ログインを待たないので外す） |
| 同期で、消えた明細に削除の印が付かない | 同じ月の明細が半分より多く（5件以上）消えて見えたため、取得の失敗を疑って印を付けていない。もう一度同期する |
| 全件チェックで、Claude に送る前に止まる | 費用の確認。内容を見て進めるか、`--yes` を付ける |
| 「CSV の印に問題があります」 | 表示された行の「書き込む」の値を、`1` などに直す。判定が「変える」ではない行の印は消す |
| 「全件チェックは、まず --dry-run で…」 | 全件チェックは、試しの CSV で印を付けてから `--from-csv` で書き込む |
| 確認待ちのものが、毎回判定し直されない | 前回の判定を使い回している。判定し直すには `--rejudge` |
| 週次の通知が来ない | `schedule status` で、前回の実行の結果を見る。PC がログオンしていない・ネットにつながっていないと動かない。通知そのものは `schedule notify-test` で試せる（Windows の設定で通知が切れていないかも確かめる） |
| 週次の通知に「自分で更新が必要な口座 N 件」と出る | 自動取得に対応していない口座がある。Zaim の連携サービスの画面で、その口座を自分で更新する（その口座の新しい明細は、次の週次で取り込まれる） |
| 週次の通知に「取り込みが 15 分で終わらず…」と出る | 銀行・カードの取り込みが遅かった。取り込みが終わったあとの明細は、次の週次で分類される。急ぐときは、あとで `sync` と `classify` を手で行う |
| 週次の通知に「データの更新を押せず…」と出る | 連携サービスの画面が変わったおそれがある。記録（`data/logs/`）を見る。`python -m tools.explore_refresh` で、ボタンの場所を調べ直せる |
| 週次の通知に「同期: … ログインできませんでした」と出る | ログインの期限が切れたか、追加の認証が出た。`python -m zaim_tool sync` を画面ありで実行して、ログインし直す |
