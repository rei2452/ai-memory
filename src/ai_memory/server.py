"""記憶の操作を MCP の道具として公開するサーバー。store だけを使う。"""

from __future__ import annotations

import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import StrictInt

from ai_memory.store import (
    CATEGORIES,
    Embedder,
    HistoryEntry,
    Memory,
    MemoryStore,
    MemoryStoreError,
    OllamaEmbedder,
    SearchHit,
)

DEFAULT_DIR_NAME = ".ai-memory"  # 利用者のホームフォルダの下に作る
ENV_MEMORY_DIR = "AI_MEMORY_DIR"

INSTRUCTIONS = f"""\
この道具は、利用者についての記憶を Markdown ファイルで管理します。

- 会話を始めたら memory_overview を呼び、記憶の概要を読む。
- 質問が利用者個人に関係しそうなとき（持ち物、好み、過去の決定）は、memory_search か \
memory_read で詳細を確かめてから答える。
- 覚える価値のある情報（持ち物の型番、はっきり述べた好みや考え方、決めたこと）が出てきたら、\
聞かずに memory_save で保存し、「〇〇を記憶しました」と一言伝える。
- memory_search は、言葉が違っても意味の近い記憶を見つける（「洗濯物」で洗濯機の記憶など）。\
結果の「キーワード」「意味」は、どちらで当たったか。意味で当たったものは関係が薄いこともあるので、\
memory_read で中身を確かめてから使う。見つからないときは、言い換え（漢字・カタカナ・英語、\
上位の言葉）で探し直す（例：「ランドリー」で見つからなければ「洗濯」）。
- 新しく保存するときは、id に「分類/英数字の名前」（例：possession/washing-machine）を渡す。\
名前は半角英小文字・数字・ハイフンだけにする。id を省くと日本語のタイトルから名前を作れず、\
memory、memory-2 のような名前になる。同じ id があると上書きになるので、概要で重ならないことを\
確かめてから渡す。
- memory_save が「読めないファイルがあります」と断ったら、利用者が手で書いたファイルなので\
上書きしない。別の id で保存するか、そのファイルを確かめてもらうよう伝える。
- 既にある記憶と食い違う情報が出たら、新しく作らずに既存の記憶を（その id を渡して）更新する。
- 調べてわかったこと（取扱説明書の URL、手入れの手順など）を保存するときは、links で関係する\
持ち物の記憶とつなぐ（例：links=["possession/washing-machine"]）。URL は links に入れてよい。\
memory_read の結果の「つながり」「この記憶につながっている記憶」から、関係する記憶をたどれる。
- 概要の末尾に「整理の候補が N 組あります」と出たら、memory_tidy_candidates で組を見て、\
memory_read で中身を確かめる。同じ内容なら 1 件にまとめ（片方を更新し、もう片方を \
memory_delete）、食い違うなら新しい方を残す。やったことは「〇〇と△△をまとめました」と一言伝える。\
同じ内容でなければ memory_tidy_dismiss で候補から外す。
- 誤って上書き・削除した記憶は、memory_history で版の一覧を見て、memory_restore で前の版に戻す。\
戻す前に、どの版に戻すかを利用者に確かめる。
- 保存・削除・元に戻すの結果に「履歴を残せなかった」とあれば、その理由を利用者に伝える\
（記憶の保存自体はできている）。
- パスワード、カード番号、口座番号、マイナンバーなどの秘密情報は保存しない。保存しようとしても\
memory_save が「秘密情報らしき文字列が含まれている」と断るので、その部分を除いて保存し直す\
（値そのものを利用者に言い直さない）。

分類：{", ".join(CATEGORIES)}
"""


def _format_hit(hit: SearchHit, show_match: bool) -> str:
    tags = f"（{', '.join(hit.tags)}）" if hit.tags else ""
    how = ""
    if show_match:
        how = f"｜{hit.match}" + (f" {hit.score:.2f}" if hit.score is not None else "")
    return f"- [{hit.id}] {hit.title}：{hit.summary}{tags}{how}"


def _format_memory(mem: Memory) -> str:
    lines = [
        f"id: {mem.id}",
        f"title: {mem.title}",
        f"summary: {mem.summary}",
        f"tags: {', '.join(mem.tags)}",
        f"created: {mem.created}",
        f"updated: {mem.updated}",
        "",
        mem.body,
    ]
    return "\n".join(lines).rstrip() + "\n"


def _with_history_note(message: str, history_error: str | None) -> str:
    return f"{message}\n（{history_error}）" if history_error else message


def _format_entry(entry: HistoryEntry) -> str:
    gone = "（この版では削除済み）" if not entry.exists else ""
    return f"- 版 {entry.version}｜{entry.date}｜{entry.operation}{gone}"


def build_server(memory_dir: Path | str, embedder: Embedder | None = None) -> MCPServer:
    """記憶フォルダ memory_dir を扱う MCP サーバーを作る。

    embedder を渡すと、検索で意味の近い記憶も探す（None ならキーワード検索だけ）。
    """
    store = MemoryStore(memory_dir, embedder=embedder)
    server = MCPServer(name="ai-memory", instructions=INSTRUCTIONS)

    @server.tool()
    def memory_overview() -> str:
        """記憶の概要（分類ごとの 1 行要約）を返す。会話の最初に 1 回呼ぶ。"""
        try:
            text = store.overview()
            tidy = store.tidy_candidates(refresh_vectors=False)
        except MemoryStoreError as e:
            raise ToolError(str(e)) from e
        if tidy.pairs:
            text += (
                f"\n\n整理の候補が {len(tidy.pairs)} 組あります"
                "（memory_tidy_candidates で確かめる）。"
            )
        return text

    @server.tool()
    def memory_search(query: str, category: str | None = None) -> str:
        """記憶を探し、当たった記憶の id・タイトル・概要を返す（最大 10 件）。

        キーワード（空白区切りの言葉をすべて含む）で当たったものを先に、意味が近いもの
        （言葉が違っても内容が近い）を類似度の高い順に後ろに並べ、どちらで当たったかを添える。
        キーワードが空なら、分類内（分類の指定がなければ全体）の記憶をすべて返す。
        本文は返さないので、詳しく知りたいときは memory_read を使う。
        category で分類を絞り込める（空なら全体）。
        """
        try:
            result = store.search_detailed(query, category or None)
        except MemoryStoreError as e:
            raise ToolError(str(e)) from e
        lines = [_format_hit(h, result.semantic_used) for h in result.hits]
        if not lines:
            lines = ["当たる記憶はありません。"]
        if result.note:
            lines.append(f"（{result.note}）")
        return "\n".join(lines)

    @server.tool()
    def memory_read(id: str) -> str:
        """記憶 1 件の詳細（本文を含む全体）を返す。id は「分類/名前」。

        つながり先（ほかの記憶のタイトルや URL）と、この記憶をつないでいる記憶も、本文の後ろに返す。
        """
        try:
            text = _format_memory(store.read(id))
            links = store.links(id)
        except MemoryStoreError as e:
            raise ToolError(str(e)) from e
        lines = []
        if links.outgoing:
            lines += ["", "つながり："]
            for link in links.outgoing:
                if link.is_url:
                    lines.append(f"- {link.target}")
                elif link.title is None:
                    lines.append(f"- [{link.target}]（見つからない）")
                else:
                    lines.append(f"- [{link.target}] {link.title}")
        if links.backlinks:
            lines += ["", "この記憶につながっている記憶："]
            lines += [f"- [{key}] {title}" for key, title in links.backlinks]
        return text + ("\n".join(lines) + "\n" if lines else "")

    @server.tool()
    def memory_save(
        title: str,
        category: str,
        summary: str,
        body: str = "",
        tags: list[str] | None = None,
        id: str | None = None,
        links: list[str] | None = None,
    ) -> str:
        """記憶を保存する。id（「分類/英数字の名前」）があればその id で作成または上書きする。

        保存先に読めない手書きのファイルがあるときは、上書きせずにエラーを返す。

        links は、関係するほかの記憶の id か URL のリスト。省くと今のつながりを残し、
        空のリストを渡すとつながりを消す。

        summary は概要に載る 1 行（60 文字以内が目安）。保存後に概要を作り直す。
        """
        try:
            mem = store.save(
                title=title, category=category, summary=summary, body=body, tags=tags,
                memory_id=id, links=links,
            )
        except MemoryStoreError as e:
            raise ToolError(str(e)) from e
        message = f"保存しました: {mem.id}"
        if mem.kept_copy is not None:
            message += f"\n（上書き前の中身を履歴に残せず、{mem.kept_copy} に写しを残しました）"
        return _with_history_note(message, mem.history_error)

    @server.tool()
    def memory_delete(id: str) -> str:
        """記憶を _archive/ に移し、概要から外す（ファイルは完全には消さない）。"""
        try:
            dest = store.delete(id)
        except MemoryStoreError as e:
            raise ToolError(str(e)) from e
        return _with_history_note(f"アーカイブに移しました: {dest.path}", dest.history_error)

    @server.tool()
    def memory_tidy_candidates() -> str:
        """意味が非常に近い記憶の組（重複の候補）を、類似度の高い順に返す。

        同じ内容なら 1 件にまとめ（片方を更新し、もう片方を memory_delete）、食い違うなら
        新しい方を残す。同じ内容でなければ memory_tidy_dismiss で候補から外す。
        """
        try:
            result = store.tidy_candidates()
        except MemoryStoreError as e:
            raise ToolError(str(e)) from e
        lines = [
            f"- [{p.a}] {p.title_a} ↔ [{p.b}] {p.title_b}"
            f"（類似度 {p.score:.2f}）"
            for p in result.pairs
        ] or ["整理の候補はありません。"]
        if result.note:
            lines.append(f"（{result.note}）")
        return "\n".join(lines)

    @server.tool()
    def memory_tidy_dismiss(id1: str, id2: str) -> str:
        """同じ内容ではないと判断した 2 件の組を、整理の候補から外す（以後は出さない）。"""
        try:
            store.tidy_dismiss(id1, id2)
        except MemoryStoreError as e:
            raise ToolError(str(e)) from e
        return f"[{id1}] と [{id2}] を整理の候補から外しました。"

    @server.tool()
    def memory_history(id: str) -> str:
        """記憶 1 件の変更の一覧（版の番号、日時、操作）を新しい順に返す。

        消した記憶も id で引ける。前の内容に戻すときは memory_restore に版の番号を渡す。
        """
        try:
            entries = store.history(id)
        except MemoryStoreError as e:
            raise ToolError(str(e)) from e
        return "\n".join(_format_entry(e) for e in entries)

    @server.tool()
    def memory_restore(id: str, version: StrictInt) -> str:
        """記憶を、memory_history で見た版 version の内容に戻す。消した記憶も戻せる。

        戻したこと自体も履歴に 1 つの変更として残るので、戻し直すこともできる。
        指定した版が今の内容と同じなら、何もせずに「すでにその内容です」と返す。
        version は整数だけ受け付ける（true や 1.0、"1" を版 1 として扱わないため）。
        """
        try:
            mem = store.restore(id, version)
        except MemoryStoreError as e:
            raise ToolError(str(e)) from e
        if mem.unchanged:
            return f"すでにその内容です（版 {version} と今が同じなので何もしていません）: {mem.id}"
        return _with_history_note(f"版 {version} に戻しました: {mem.id}", mem.history_error)

    return server


def memory_dir_from_env() -> Path:
    """環境変数 AI_MEMORY_DIR があればそのフォルダ、なければホームフォルダの .ai-memory を返す。"""
    value = os.environ.get(ENV_MEMORY_DIR, "").strip()
    return Path(value) if value else Path.home() / DEFAULT_DIR_NAME


def main() -> None:
    build_server(memory_dir_from_env(), embedder=OllamaEmbedder()).run("stdio")
