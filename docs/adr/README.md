# 設計判断記録（ADR）

重要な設計判断を、1判断1ファイルで記録する。

## ファイル命名規則

`NNNN-短い題名.md`（`NNNN` は4桁の連番。題名は英小文字とハイフン）

## ステータス

| ステータス | 意味 |
|---|---|
| Proposed | 提案中 |
| Accepted | 採用済み |
| Deprecated | 廃止（後継なし） |
| Superseded | 別の ADR で置き換えられた（置き換えた ADR へのリンクを書く） |

## 運用

- 既存の ADR は書き換えない。判断を変えるときは新しい ADR を追加し、古い ADR のステータスを Superseded にする。

## 一覧

| 番号 | 題名 | ステータス | 日付 |
|---|---|---|---|
| [0001](0001-record-architecture-decisions.md) | ADR で設計判断を記録する | Accepted | 2026-11-15 |
| [0002](0002-browser-automation-instead-of-api.md) | Zaim API を使わず、ブラウザ操作でやり取りする | Accepted | 2026-11-02 |
| [0003](0003-sqlite-with-change-history.md) | 明細を SQLite に蓄積し、消さずに履歴を残す | Accepted | 2026-11-03 |
| [0004](0004-rules-then-claude.md) | ルールで決め、決まらないものだけ Claude で判定する | Accepted | 2026-11-04 |
| [0005](0005-single-file-html-report.md) | レポートを1つの自己完結した HTML にする | Accepted | 2026-11-03 |
| [0006](0006-sync-from-2025.md) | 同期の対象を 2025-01-01 以降にする | Accepted | 2026-11-03 |
| [0007](0007-safe-genre-writes.md) | Zaim への書き込みは1件ずつ確かめ、ツールが書き換えた明細は二度と書き換えない | Accepted | 2026-12-12 |
| [0008](0008-weekly-task-scheduler-and-toast.md) | 週次の自動実行はタスク スケジューラで動かし、確認なしで書き込み、Windows の通知で知らせる | Superseded（0012） | 2026-12-13 |
| [0009](0009-full-check-writes-from-marked-csv.md) | 全件チェックは、試しの CSV で利用者が印を付けた明細だけを書き込む | Accepted | 2026-12-13 |
| [0010](0010-press-renewal-before-weekly-sync.md) | 週次の同期の前に、連携サービスの「データを更新する」を押して、取り込みを待つ | Accepted（週次は 0012 で削除。押して待つやり方は `sync --refresh` に残る） | 2026-12-14 |
| [0011](0011-local-web-app.md) | 操作の画面は、PC の中だけで動く Web アプリにし、ボタンから今のコマンドを動かす | Accepted | 2026-12-16 |
| [0012](0012-remove-weekly-automation.md) | 週次の自動実行をやめ、データの更新・同期・分類はアプリのボタンで行う | Accepted | 2026-12-18 |
