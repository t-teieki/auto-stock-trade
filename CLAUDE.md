# auto-stock-trade

PayPay証券向けのスイングトレード支援ツール（企画段階）。

## セッション開始時に必ずやること
1. `docs/ROADMAP.md` を読み、「0. 現在地」「2. 決定ログ」「3. 未決事項」を把握する
2. 作業が終わったら、`docs/ROADMAP.md` の現在地・チェックリスト・決定ログを更新する

## 実行環境（WSL）
- Python の実行・テスト・git push は **WSL（Ubuntu-22.04）で行う**（D-19）。リポジトリは Windows 側の `C:\project\株自動取引\auto-stock-trade` に置いたまま、WSL からは `/mnt/c/project/株自動取引/auto-stock-trade` として使う
- `.venv` は WSL で作った Linux 用。**Windows 側で `uv` や `python -m uv` を実行しない**（`.venv` が壊れる）
- GitHub への SSH 認証は WSL 側の鍵で通る。Windows 側の鍵では push できない
- Windows 上の Claude Code から実行するときは、日本語パスの文字化けを避けるため glob で cd する:
  `wsl.exe -d Ubuntu-22.04 -- bash -lc 'cd /mnt/c/project/*/auto-stock-trade && uv run pytest'`
- ファイルの読み書き（Read/Edit/Write）は Windows のパスのままでよい
- 株価の DB は WSL 側の `~/.local/share/auto-stock-trade/market.db`（環境変数 `AST_DB_PATH` で変更可）。Git には含めない

## 開発コマンド（WSL 内で実行）
```
uv sync                                    # 依存ライブラリを入れる
uv run pytest                              # テスト
uv run ruff check . && uv run ruff format .   # コードのチェックと整形
uv run python scripts/update_universe.py   # 銘柄マスタを更新する
uv run python scripts/check_tickers.py     # 全銘柄が yfinance で取れるか確認する
uv run python scripts/fetch_prices.py      # 日足を取得して DB に保存し、品質チェックも行う（初回10年分、以降は差分）
uv run python scripts/check_quality.py     # 品質チェックの結果を詳しく見る（--all で warn も表示）
uv run python scripts/backtest.py          # 戦略のバックテスト（結果は docs/backtests/ に書き出す）
uv run python scripts/experiments/c6_drawdown.py   # C6 の下落対策の比較（Q12、約2分半）
uv run python scripts/experiments/broker_compare.py   # PayPay証券と SBI証券の比較（Q13、約15分）
uv run python scripts/fetch_index_members.py   # S&P500・日経225 の過去の採用銘柄を復元する（Wikipedia）
uv run python scripts/experiments/fetch_research_prices.py   # 過去の採用銘柄の日足を research.db に保存する
uv run python scripts/experiments/c6_bias.py   # C6 の偏りの検証（D-30、約17分）
uv run python scripts/experiments/all_assets.py   # 全資産・保有期間おまかせの検証（D-31、約40秒。レポートの「点検」は手書きなので、同じ日に再実行すると消える）
uv run python scripts/experiments/short_term.py   # スイング・デイトレードの戦術の横並び検証（D-32、約2分）
uv run python scripts/experiments/rsi_sweep.py   # RSI の使い方の網羅検証（D-33、約2分半）
uv run python scripts/fetch_index_members.py --first-month 2013-06 --out data/index_members_long.csv   # 2013年からの採用銘柄（検証ループ用）
uv run python scripts/experiments/fetch_long_prices.py   # 検証ループ用の日足（2013年〜）を research_long.db に保存する
uv run python scripts/experiments/strategy_loop.py L04   # 検証ループを1つ実行（結果は experiments/results/。記録は experiments/log.md）
uv run python scripts/experiments/strategy_loop.py --board   # 全ループの一覧（experiments/results/board.md）
uv run python scripts/experiments/strategy_loop.py --final L04:US_etf:SBI   # 最終テスト（2024年〜）。最後に1回だけ。実行済み（D-37）
```

- 検証ループの前提・合格ラインは `docs/research.md` の 3・9 節、評価の仕組みは `src/auto_stock_trade/evaluation.py`
- 最終テストの期間（2024年〜）は、`--final` を付けたときしか計算しない。もう一度使うと「最後に1回だけ」が崩れるので、新しい戦略の判定には使わない

## Git の運用
- **ブランチは作らず、すべて main に直接コミットする**（ユーザーの指示、2026-11-28）
- コミットとプッシュは WSL の git で行う（作成者は t-teieki になる）

## 方針
- 決定事項は `docs/ROADMAP.md` の決定ログに日付と理由をつけて残す。会話の中だけで終わらせない
- ユーザーは株の知識が浅め。専門用語を使うときは短い説明を添え、新しい用語は ROADMAP の用語メモに追加する
- 維持コストは月0円が目標。有料サービスを提案するときは、月額と運用資金を比べて書く
