# ai-memory

AI の記憶を Markdown ファイルに外出しし、ローカル MCP サーバー経由で読み書きするツール。使い方は `README.md`、紹介としくみのページは `docs/architecture.html`。

## プロジェクト設定
- 言語・実行環境：Python 3.11 以上（確認しているのは Windows）、MCP 公式 SDK（`mcp` パッケージ）、仮想環境 `.venv`
- テスト：`.venv\Scripts\python tools\run_tests.py`（約 2 分。ファイルごとに同時に流す）。時間のかかるテストも流すときは `--slow`（約 8 分）。本物の Ollama を使うテストは `.venv\Scripts\python -m pytest -m ollama`
- Lint・型チェック：`.venv\Scripts\python -m ruff check .`、`.venv\Scripts\python -m mypy tools src tests main.py`
- 自動チェック：`sh .githooks/install` で有効にする。コミット前に個人情報の検査、ruff、mypy、pytest を実行し、失敗したらコミットを止める（`store.py` を変えたときは slow テストも）。送信前には、これから送るコミットの個人情報を検査する
- 秘密情報・危険パターンの検査：ruff の bandit 系ルール（S）と `tools/personal_info.py`（個人情報）。API キーの直書きはどちらでも止まらないことがあるので、自分で確かめる
- 評価コマンド：なし
- 評価専用データ：なし
- 仕様書・計画書の場所：なし（使い方は `README.md`、しくみは `docs/architecture.html`）
- 触ってはいけないもの：実際の記憶フォルダ（既定は `%USERPROFILE%\.ai-memory`）。テストは一時フォルダで行う

## 依存関係のルール
循環参照は禁止。
- `store`（ファイルの読み書き、検索、概要づくり）は MCP に依存しない。
- `history`（記憶フォルダ専用の git）は store からだけ呼び、ほかのモジュールに依存しない。
- `secrets`（秘密情報の検出）は純粋な関数だけを置き、ほかのモジュールに依存しない。
- `vectors`（埋め込みと類似度。Ollama への通信）は標準ライブラリだけに依存し、store から呼ぶ。
- `server`（MCP の道具）は `store` だけを使う。
- `web`（ブラウザで見て直す画面）は `store` と、記憶フォルダの決め方（`server.memory_dir_from_env`）だけを使う。

## 書き方
- テスト、説明、例に、自分や知人の名前・持ち物の型番・メールアドレス・利用者名入りのパスを書かない。架空のもの（たろう、AB-1234、`C:\Users\<名前>`）を使う。
- API キーに似せた例は、GitHub の送信時の検査に止められないように、実行時に文字列をつなげて作る。

## 資料のデザイン
- 資料は `docs/` に 1 ファイルで完結する HTML として置く（外部の CSS・JS・フォントは読み込まない）。
- 色は、黄（#ffd60a）、黒（#161616）、白（#fffdf6）、灰色（#5d5d5d）を使う。細い線と薄い文字は、その中間の色でよい。場面ごとに背景の色を塗り替える。フォントは Yu Gothic / Meiryo。
- 大きな見出しで、1つの場面に言うことは1つにする。細かい中身は、後ろの「くわしく」にたたんで置く。
- 番号の付いた大きな場面には、押して試せるものを1つ置く。動きは、押したときと、カーソルを乗せたときに付ける。スクロールに合わせた動きは付けない。動きを減らす設定（`prefers-reduced-motion`）では止める。
- 押した結果には、実物で確かめた動きと数字だけを出す。
