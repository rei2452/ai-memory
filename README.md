# ai-memory

AI との会話で覚えておきたいこと（持ち物の型番、好み、決めたこと）を、PC の中の Markdown ファイル（メモ帳で読める、ただの文字のファイル）に保存するツール。新しいチャットでも、同じ PC の別の AI でも、その記憶を使って答えられる。

**English summary** — A local MCP server that keeps what an AI should remember about you (belongings, preferences, decisions) as plain Markdown files on your own PC. The AI reads a one-line-per-memory overview first and opens the details only when needed. Any MCP client on the same PC, such as Claude Code or Claude Desktop, can share the same memories. Tested on Windows only. The UI, the tool messages and the instructions sent to the AI are in Japanese. MIT License.

![記憶の一覧の画面。好み、持ち物、決めたことが分類ごとに並ぶ](docs/images/list.png)

会話の例（別々のチャット）：

> **あなた**：うちの洗濯機は AB-1234 だよ
>
> **AI**：洗濯機の型番を記憶しました。

> **あなた**：洗濯機の槽洗浄のやり方は？
>
> **AI**：（記憶から型番 AB-1234 を読んで）AB-1234 の槽洗浄は…

## できること
- **AI が自分で覚える**：会話に出た型番や好みを AI が保存し、一言伝える。
- **最初は概要だけ読む**：AI は 1 件 1 行の概要を読み、必要な記憶だけ中身を開く。記憶が増えても会話が重くなりにくい。
- **複数の AI で共有する**：Claude Code と Claude Desktop から、同じ記憶を使える。
- **意味の近さで探す**：「洗濯物」で洗濯機の記憶が見つかる（PC の中で AI のモデルを動かす無料の道具 Ollama と、モデル bge-m3 を入れたとき。なくても言葉の検索はできる）。
- **前の版に戻す**：上書きや削除をしても、履歴から戻せる（ファイルの変更の履歴を残す道具 Git が必要）。
- **画面で見て直す**：ブラウザで一覧、検索、書き換え、削除ができる（削除した記憶も、完全には消えない）。

紹介としくみのページは [docs/architecture.html](docs/architecture.html)（ダウンロードしてブラウザで開く）。

## 動く環境
| もの | 必要か | 補足 |
|---|---|---|
| Windows | 必要 | Windows 11 で確認。Mac と Linux は未確認 |
| Claude Code か Claude Desktop | どちらか | MCP（AI に道具を足すための共通の決まり）に対応したほかのアプリは未確認 |
| [Git](https://git-scm.com/) | Claude Code では必要 | Claude Desktop では、なくても使える。前の版に戻すときに要る |
| [uv](https://docs.astral.sh/uv/) | Claude Code では必要 | Python（ai-memory を動かすプログラム）と部品を用意する道具。Claude Desktop だけで使うなら要らない。ただし、記憶を見て直す画面を開くときは要る |
| [Ollama](https://ollama.com/) | なくてもよい | 意味の近さで探すときに使う。モデル bge-m3（約 1.2 GB）も要る（[準備](#意味の近さで探すベクトル検索)） |

Python は、自分で入れなくてよい。入れるときか、最初に使うときに自動で用意される（「開発に参加する」の手順だけは、自分で入れる）。

まだ確かめていないこと（未確認）：
- Claude Desktop の画面から、拡張ファイル（ai-memory を足すためのファイル `ai-memory.mcpb`）を入れる手順。このファイルの起動コマンドが動くことだけは確かめた
- GitHub からの取得（拡張ファイルのダウンロード、Claude Code に入れるコマンド、画面を開くコマンド）。Claude Code に入れるコマンドと画面を開くコマンドは、PC の中に置いた同じファイルで動くことを確かめた

## 入れ方
先に[知っておいてほしいこと](#知っておいてほしいこと)に目を通す。使うアプリの方だけ入れればよい。両方に入れても、記憶は同じ場所にたまる。

### Claude Desktop
1. 拡張ファイル [ai-memory.mcpb](https://github.com/rei2452/ai-memory/releases/latest/download/ai-memory.mcpb) をダウンロードする。
2. Claude Desktop の設定で「拡張機能」を開き、「拡張機能をインストール…」からダウンロードしたファイルを選ぶ（ボタンが見当たらないときは、同じ画面の「詳細設定」の中を探す）。
3. 確認の画面で「インストール」を押す。必要な Python と部品は、Claude Desktop がこのときに自動で用意する（ネットにつながっている必要がある）。

### Claude Code
1. PowerShell（文字で命令を打つ Windows の画面。スタートメニューで「PowerShell」と探して開く）に次を貼り、Enter を押して uv を入れる。[Git](https://git-scm.com/) がなければ、続けて `winget install Git.Git` で入れる。
   ```powershell
   winget install astral-sh.uv
   ```
2. PowerShell を閉じて開き直してから、Claude Code を起動し直す（VS Code やデスクトップアプリで使うなら、そのアプリごと閉じて開き直す。開いたままだと uv が見つからない）。入力欄に次を順に打つ。
   ```
   /plugin marketplace add rei2452/ai-memory
   ```
   ```
   /plugin install ai-memory@ai-memory
   ```
3. Claude Code をもう一度開き直す。最初の 1 回は Python と部品を取ってくるので、使えるまで数十秒かかることがある。つながらないときは `/mcp` からつなぎ直す。

### Git について
「前の版に戻す」には [Git](https://git-scm.com/) が要る（`winget install Git.Git`）。Claude Desktop では、なくても使い始められる。その場合は、保存のたびに「履歴を残せなかった」と出て、上書き前の中身は写しだけが残る。

### 入ったか確かめる
新しいチャットで「うちの洗濯機は AB-1234 だよ」と話し、AI が「記憶しました」と答えればよい。別の新しいチャットで「うちの洗濯機の型番は？」と聞くと、記憶から答える。

同時に両方から使っても、同じ記憶フォルダを安全に共有できる（操作は 1 つずつ順に行う）。

## 使い方
ふだんは、いつもどおり AI と話すだけでよい。覚えてほしいときは「〇〇を記憶して」、見たいときは「記憶の概要を見せて」、消したいときは「〇〇の記憶を消して」と頼む。消した記憶は一覧や検索に出なくなるが、中身は PC に残る（[知っておいてほしいこと](#知っておいてほしいこと)）。

この後の説明に出てくる `memory_save` のような `memory_` で始まる名前は、AI が使う道具の名前。自分で打つ必要はない。

### 記憶の場所
既定は、ホームフォルダの下の `.ai-memory`（`C:\Users\<名前>\.ai-memory`）。最初に使ったときに作られる。変えるときは、使うアプリの両方で同じ場所にする。
- Claude Desktop：設定の「拡張機能」で ai-memory を開き、「記憶の保存場所」を選ぶ。
- Claude Code：PowerShell で `setx AI_MEMORY_DIR "D:\my-memories"` を実行し、PowerShell（VS Code やデスクトップアプリで使うなら、そのアプリごと）を閉じて開き直してから、Claude Code を起動する。開いたままの画面から起動すると、前の場所に保存される。
- 設定ファイルに自分で登録したとき（「開発に参加する」）は、`env` に書く。
```json
"env": { "AI_MEMORY_DIR": "D:\\my-memories" }
```
分類ごとのフォルダに 1 件 1 ファイルで保存され、全体の 1 行要約が `index.md`（概要）に自動で作られる。下の説明の「記憶フォルダ」は、この場所を指す。

### 記憶を見て直す画面
```powershell
uvx --python 3.11 --from https://github.com/rei2452/ai-memory/archive/refs/tags/v0.1.0.zip ai-memory-web
```
- uv が必要（`winget install astral-sh.uv`。入れた後は PowerShell を開き直す）。`AI_MEMORY_DIR` で場所を変えているときは、先に `$env:AI_MEMORY_DIR = "D:\my-memories"` を実行する。
- 表示された URL（`http://127.0.0.1:8765/?t=...`）をブラウザで開く。分類ごとの一覧、検索、1 件の中身（つながり、この記憶につながっている記憶、履歴）が見られる。
- 自分の PC（127.0.0.1）からしか開けない。URL の `t=` は起動のたびに変わる合言葉で、これがないと開けない。ほかの人に渡さない。番号を変えるときは末尾に番号を付ける（例：`ai-memory-web 8800`）。

  ![1 件の記憶のページ。本文、履歴の「この版に戻す」、「この記憶を直す」が並ぶ](docs/images/memory.png)
- 1 件のページから「この記憶を直す」「アーカイブへ移す」（記憶フォルダの `_archive` に移し、一覧から外す）、履歴の「この版に戻す」ができる。一覧の「＋ 新しい記憶」で新しく作れる。AI からの保存と同じように、秘密情報と id（`possession/washing-machine` のような、記憶ごとの名前）の形を検査し、履歴に残す。AI と同時に保存しても、1 つずつ順に書き込む。
- 止めるときは Ctrl+C。

### 意味の近さで探す（ベクトル検索）
- 検索は、言葉が含まれる記憶（キーワード）に加えて、意味の近い記憶も探す。結果には、どちらで当たったかが「キーワード」「意味 0.52」のように付く。
- 意味の近さは、PC の Ollama で動かす埋め込みモデル（文章の意味を数字の並びに直すもの）bge-m3 で測る。PC の外には通信しない。使わなくてもよい。準備（[Ollama](https://ollama.com/) を入れてから。約 1.2 GB）：
  ```powershell
  ollama pull bge-m3
  ```
- Ollama が動いていないときは、キーワード検索だけで答え、結果にそのことが出る。Ollama がモデルを読み込んでいない最初の 1 回は、20 秒ほどかかることがある。
- 埋め込みは記憶フォルダの `.vectors.json` に保存され、中身が変わった記憶だけ作り直す。消しても次の検索で作り直されるので、困ったら消してよい。記憶の履歴には入らない。
- bge-m3 は、カタカナの外来語と漢字の言葉（「ランドリー」と「洗濯」など）を結びつけるのが苦手。見つからないときは AI が言い換えて探し直す。

### 記憶どうしのつながり
- `memory_save` の `links` に、関係するほかの記憶の id や URL を入れられる（例：洗濯機の説明書の記憶から `possession/washing-machine` へ）。省くと今のつながりを残し、空のリストで消す。
- `memory_read` は、つながり先のタイトルと、逆にこの記憶をつないでいる記憶も返す。つながり先がないときは「見つからない」と添える。概要には載せない。

### 記憶の整理（重複の候補）
- 意味がとても近い記憶の組（類似度 0.80 以上）を、重複の候補として `memory_tidy_candidates` で見られる。概要の末尾にも「整理の候補が N 組あります」と出る（保存済みの埋め込みで数えるので、Ollama は呼ばない）。
- 判断は AI に任せている。同じ内容なら 1 件にまとめ、食い違うなら新しい方を残し、「〇〇と△△をまとめました」と一言伝える。履歴があるので元に戻せる。
- 同じ内容ではない組は `memory_tidy_dismiss` で候補から外し、以後は出さない（記憶フォルダの `.tidy-dismissed.json` に記録）。

### 記憶の履歴（元に戻す）
保存・削除・元に戻すのたびに、記憶フォルダ専用の git（PC の外には送らない）に自動で記録する。最初の操作のときに git が作られ、それまでの中身が最初の記録になる。
- 誤って上書き・削除したときは、AI に「洗濯機の記憶を前の状態に戻して」のように頼む。AI は `memory_history` で版の一覧を見て、`memory_restore` で戻す。戻したこと自体も履歴に残る（今と同じ内容の版を指定したときは、何もせず「すでにその内容です」と返す）。
- 最後の記録の後にメモ帳などで手で書き換えた中身は、上書き保存・削除・元に戻す操作の前に、「手での変更（上書きの前に記録）」のように先に履歴に残る。その版にも AI や画面から戻せる。ただし、手書きの中身が読めないとき（UTF-8 でない、先頭の `---` で囲んだ部分がないなど形式が崩れている）は、履歴に残るだけで、AI や画面からは戻せない。取り出したいときは AI に「履歴の○番の版の中身を git で取り出して」と頼む。
- git が入っていない、または履歴の記録（コミット）に失敗したときも記憶の保存はできる。上書き前の中身を履歴に残せないときは、記憶フォルダの `_archive` に写しを残してから上書きする（写しは自分で開いて取り出す。履歴の一覧にも、画面にも出ない）。写しも残せなければ上書きを断る。削除した記憶は、いつも `_archive` に移る。元に戻す操作は、今の中身を履歴に残せないときは断る。AI からの操作では、結果に「履歴を残せなかった」と理由が出る。画面からの操作では出ない。画面で保存したときは、その記憶のページの履歴に新しい版があるかで確かめられる。
- 履歴は同じドライブの中にあるだけで、ドライブ自体が壊れたときは守れない。
- 記憶フォルダの git は、自分の PC 全体の git の設定（`.gitconfig`、全体の gitignore と attributes など）を読まないので、記憶のファイルが全体の設定のせいで履歴から外れることはない。
- 自分で見るときは、`git -C $HOME\.ai-memory log` などの読むだけのコマンドを使う。`status`、`add`、`commit`、`checkout` などの書き込む操作はしない（ai-memory の記録と重なって壊れるおそれがある）。

### この PC の MCP サーバーにつなげない AI で使う（Web 版の ChatGPT や Gemini、スマホのアプリなど）
ai-memory はこの PC の中だけで動くので、これらの AI は記憶フォルダを直接読めない。概要や記憶のファイルを会話に貼って使う。

#### 記憶を使ってもらう
1. 記憶フォルダの `index.md`（概要）をメモ帳などで開き、中身をすべてコピーする。
   概要は、Claude Code か Claude Desktop で記憶を使うたびに最新に作り直される。手でファイルを足した直後は、どちらかで「記憶の概要を見せて」と頼んでから開く。
2. 会話の最初に、次の一文を付けて貼る。
   ```
   以下は私についての記憶の概要です。質問に関係するものがあれば使って答えてください。
   詳しく知りたい記憶があれば、その id（[ ] の中）を教えてください。
   ```
3. AI が詳しい内容を求めたら、その id のファイル（例：`possession/washing-machine` なら `possession\washing-machine.md`）を開いて、中身を貼る。

概要には記憶の 1 行要約だけが載る。貼る前に、その AI に渡してよい内容か目を通す。

#### 新しく覚えたことを残す
これらの AI は記憶ファイルを書けない。会話で覚えておきたいことが出てきたら、次のどちらかで残す。
- Claude Code か Claude Desktop に「〇〇を記憶して」と伝える（おすすめ）。
- 自分でファイルを作る。記憶フォルダの `<分類>\<半角英小文字の名前>.md` に、次の形で書く。分類は profile、preference、possession、knowledge、project のどれか。
  ```markdown
  ---
  id: possession/rice-cooker
  title: 炊飯器
  summary: AB-5678（2025年購入）
  tags: [家電]
  ---
  本文（詳細）
  ```
  形式が合わないファイルは、概要の末尾に「読めなかったファイル」として理由付きで表示される。

## できないこと・注意
### 知っておいてほしいこと
1. **記憶は暗号化されない**。PC の中に、そのまま読める文字で保存される。PC を使えるほかの人や、ほかのプログラムからも読める。
2. **読んだ記憶は、使っている AI のサービスに送られる**。ai-memory 自体は PC の外に通信しないが、AI が受け取った概要や記憶は、会話の一部としてその AI の提供元に送られる。送りたくないことは保存しない。
3. **秘密情報の検査には見逃しがある**。パスワードやカード番号らしきものは保存を断るが、すべては見つけられない。
4. **消した記憶も、中身は PC に残る**。消すと記憶フォルダの `_archive` に移る。Git があれば履歴にも残る。上書きする前の中身も、履歴か `_archive` に残る。完全に消す機能はない。
5. **AI のアプリに元からある記憶の機能とは別のもの**。両方を使うと、記憶が2か所に分かれる。どちらを使うかを決めておく。Claude Code なら、自動記憶を止めて、`CLAUDE.md` に「記憶は ai-memory を使う」と書く。

### できないこと
- 会話の全文は残さない。残すのは、AI が覚える価値があると判断したことと、自分で頼んだり書いたりしたことだけ。
- スマホのアプリや Web 版の AI からは、直接は使えない（[貼り付けて使う](#この-pc-の-mcp-サーバーにつなげない-ai-で使うweb-版の-chatgpt-や-geminiスマホのアプリなど)）。
- ほかの PC と記憶を同期する機能はない。ドライブの故障に備えるバックアップもしない。備えるなら、記憶フォルダの写しを別のドライブに自分で作る。
- 画面と、AI に渡す説明は日本語だけ。

### 秘密情報の拒否
AI に「保存しない」と指示しているだけでなく、`memory_save` が保存の前に調べ、次のものがあれば何も書かずに断る。断るときは種類と欄（id、title、summary、tags、links、body）だけを返し、見つけた値は返さない。全角の数字や、空白・ハイフンの区切りがあっても見つける。
- カード番号（13〜19 桁で、カード番号の検査式に合うもの）
- マイナンバー（12 桁で、最後の検査用数字が合うもの）
- パスワード（「パスワード」「password」「暗証番号」「PIN」のあとに、「:」「=」「は」、かぎ括弧、引用符をはさんで続く値。空白だけをはさむときは、数字を含む値だけ。`"password": "…"` のような JSON の書き方も見つける。値は英数字・記号 4 文字以上。よく知られたパスワード管理ソフトの名前（1Password、Bitwarden、Proton Pass、Google パスワードマネージャー、iCloud キーチェーンなど）と伏せ字は値とみなさない）
- API キー・トークン（`sk-`、`ghp_`、`github_pat_`、`AKIA`、`xox` などで始まるよく知られた形と秘密鍵）
- 口座番号（「口座」と同じ行にある 7 桁の数字）

型番、電話番号、日付、郵便番号は断らない（「口座」と同じ行に 7 桁の数字があるときは、郵便番号でも断る）。手で置いたファイルは調べず、そのまま読める。

誤検出を減らすために、見つける範囲を絞っている。カード番号とマイナンバーは、区切りがないか、よく使われる区切り方（4-4-4-4 など）のときだけ見つける（空白 2 つや 8 桁ずつの区切りは見逃す）。日本語や 3 文字以下のパスワードと、「パスワードabcd1234」「パスワード correct-horse」「パスワードを hunter22 に変えた」のような書き方も見逃す。プログラムの検査は最後の守りで、AI が保存しないことが前提。

## 開発に参加する
必要なもの：Python 3.11 以上と Git。PowerShell で、入れたいフォルダに移動してから実行する。
```powershell
git clone https://github.com/rei2452/ai-memory.git
```
```powershell
cd ai-memory
```
```powershell
py -3 -m venv .venv
```
```powershell
.venv\Scripts\python -m pip install -e ".[dev]"
```
次を実行すると、登録に使う起動プログラムの場所が表示される。
```powershell
(Resolve-Path .venv\Scripts\ai-memory.exe).Path
```

### AI に登録する
下の例の `C:\\tools\\ai-memory\\…` を、上で表示された場所に置き換える。JSON の中では `\` を `\\` と 2 つ書く。設定ファイルに `mcpServers` がまだなければ例をそのまま足し、すでにあればその中に `"ai-memory": { … }` の部分だけを足す。どちらも、前後の項目との間を `,` で区切る。

**Claude Code（すべてのプロジェクトで使う）**：`%USERPROFILE%\.claude.json` のいちばん外側の `mcpServers` に追加し、Claude Code を開き直す。
```json
"mcpServers": {
  "ai-memory": {
    "type": "stdio",
    "command": "C:\\tools\\ai-memory\\.venv\\Scripts\\ai-memory.exe",
    "args": [],
    "env": {}
  }
}
```

**Claude Desktop**：設定画面の「開発者」から設定ファイル（`claude_desktop_config.json`）を開き、`mcpServers` に追加して Claude Desktop を再起動する。
```json
"mcpServers": {
  "ai-memory": {
    "command": "C:\\tools\\ai-memory\\.venv\\Scripts\\ai-memory.exe"
  }
}
```

拡張機能やプラグインでも入れているときは、二重に動かないように片方を外す。画面は `.venv\Scripts\ai-memory-web` で開ける。

### 自動チェック
```powershell
& "$(Split-Path (Get-Command git).Source)\..\bin\sh.exe" .githooks/install
```
- このコマンドで、コミットと送信の前の自動チェックが有効になる（個人情報の検査、ruff、mypy、pytest）。Git Bash なら `sh .githooks/install`。
- 作成者のメールアドレスは、GitHub の非公開用アドレス（`…@users.noreply.github.com`）でないとコミットが止まる。
- 自分の名前などを検査に加えるときは、1 行に 1 語ずつ書いたファイルをこのフォルダの外に置き、`git config personalinfo.words <ファイル>` で指す。
- Claude Desktop 用の拡張ファイルは `.venv\Scripts\python tools\build_mcpb.py` で `dist` に作る（最後のコミットの中身から作る）。GitHub の Releases に `ai-memory.mcpb` の名前で置く。
- 版を上げるときは、`pyproject.toml`、`packaging/mcpb/manifest.json`、`.claude-plugin/plugin.json`、この README の画面のコマンドの版をそろえ、`uv lock` を実行する。公開するときは `v0.1.0` の形のタグを付ける。
- テストやモジュールの決まりは [CLAUDE.md](CLAUDE.md) にある。

## ライセンス
[MIT](LICENSE)
