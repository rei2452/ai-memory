"""MCP サーバー（server.py）のテスト。SDK のインメモリ接続と stdio 接続で確かめる。"""

from __future__ import annotations

import re
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp_types import CallToolResult, TextContent

from ai_memory import server as server_module
from ai_memory.server import (
    ENV_MEMORY_DIR,
    INSTRUCTIONS,
    build_server,
    memory_dir_from_env,
)

TOOLS = {
    "memory_overview",
    "memory_search",
    "memory_read",
    "memory_save",
    "memory_delete",
    "memory_history",
    "memory_restore",
    "memory_tidy_candidates",
    "memory_tidy_dismiss",
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def memory_dir(tmp_path: Path) -> Path:
    return tmp_path / "memories"


@pytest.fixture
async def client(memory_dir: Path) -> AsyncIterator[Client]:
    async with Client(build_server(memory_dir)) as c:
        yield c


def _text(result: CallToolResult) -> str:
    assert len(result.content) == 1
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


async def _call(client: Client, name: str, args: dict[str, Any] | None = None) -> str:
    result = await client.call_tool(name, args or {})
    assert isinstance(result, CallToolResult)
    assert not result.is_error, _text(result)
    return _text(result)


async def _call_error(client: Client, name: str, args: dict[str, Any]) -> str:
    result = await client.call_tool(name, args)
    assert isinstance(result, CallToolResult)
    assert result.is_error
    return _text(result)


WASHER = {
    "title": "洗濯機",
    "category": "possession",
    "summary": "パナソニック NA-LX129C",
    "body": "2024年購入。ドラム式。",
    "tags": ["家電", "洗濯"],
    "id": "possession/washing-machine",
}


@pytest.mark.anyio
async def test_lists_all_tools(client: Client) -> None:
    tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == TOOLS


@pytest.mark.anyio
async def test_save_then_overview_search_read(client: Client, memory_dir: Path) -> None:
    assert await _call(client, "memory_save", WASHER) == "保存しました: possession/washing-machine"
    assert (memory_dir / "possession" / "washing-machine.md").exists()

    overview = await _call(client, "memory_overview")
    assert "- [possession/washing-machine] 洗濯機：パナソニック NA-LX129C（家電, 洗濯）" in overview

    found = await _call(client, "memory_search", {"query": "ドラム式"})
    assert "[possession/washing-machine] 洗濯機" in found
    assert "2024年購入" not in found  # 本文は返さない

    detail = await _call(client, "memory_read", {"id": "possession/washing-machine"})
    assert "title: 洗濯機" in detail
    assert "2024年購入。ドラム式。" in detail
    assert "tags: 家電, 洗濯" in detail


@pytest.mark.anyio
async def test_search_category_filter_and_no_hit(client: Client) -> None:
    await _call(client, "memory_save", WASHER)
    assert "当たる記憶はありません" in await _call(
        client, "memory_search", {"query": "洗濯機", "category": "profile"}
    )
    assert "washing-machine" in await _call(
        client, "memory_search", {"query": "洗濯機", "category": "possession"}
    )


@pytest.mark.anyio
async def test_save_with_existing_id_updates(client: Client) -> None:
    await _call(client, "memory_save", WASHER)
    await _call(client, "memory_save", {**WASHER, "summary": "NA-LX129D に買い替え"})
    detail = await _call(client, "memory_read", {"id": "possession/washing-machine"})
    assert "summary: NA-LX129D に買い替え" in detail
    overview = await _call(client, "memory_overview")
    assert overview.count("[possession/washing-machine]") == 1


@pytest.mark.anyio
async def test_save_without_id_creates_new(client: Client) -> None:
    args = {k: v for k, v in WASHER.items() if k != "id"}
    assert await _call(client, "memory_save", {**args, "title": "Air Con"}) == (
        "保存しました: possession/air-con"
    )


@pytest.mark.anyio
async def test_delete_moves_to_archive(client: Client, memory_dir: Path) -> None:
    await _call(client, "memory_save", WASHER)
    result = await _call(client, "memory_delete", {"id": "possession/washing-machine"})
    assert result == "アーカイブに移しました: _archive/possession/washing-machine.md"
    assert (memory_dir / "_archive" / "possession" / "washing-machine.md").exists()
    assert "washing-machine" not in await _call(client, "memory_overview")
    assert "当たる記憶はありません" in await _call(client, "memory_search", {"query": "洗濯機"})


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("memory_read", {"id": "../secret"}),
        ("memory_read", {"id": "possession/../../x"}),
        ("memory_read", {"id": "C:/Windows/win"}),
        ("memory_read", {"id": "possession/none-such"}),
        ("memory_read", {"id": "possession/abc\n"}),
        ("memory_save", {**WASHER, "id": "possession/abc\n"}),
        ("memory_delete", {"id": "possession/washing-machine\n"}),
        ("memory_delete", {"id": "../../x"}),
        ("memory_save", {**WASHER, "id": "possession/../../evil"}),
        ("memory_save", {**WASHER, "id": "profile/washing-machine"}),
        ("memory_save", {**WASHER, "category": "secret", "id": None}),
        ("memory_search", {"query": "x", "category": "../"}),
    ],
)
async def test_bad_input_returns_error_and_server_keeps_working(
    client: Client, memory_dir: Path, tool: str, args: dict[str, Any]
) -> None:
    message = await _call_error(client, tool, args)
    assert message.strip()
    assert "Traceback" not in message
    # サーバーは落ちずに次の呼び出しに答える
    assert "記憶の概要" in await _call(client, "memory_overview")
    assert not (memory_dir.parent / "evil.md").exists()
    assert not (memory_dir.parent / "x.md").exists()


@pytest.mark.anyio
async def test_store_error_message_reaches_client(client: Client) -> None:
    message = await _call_error(client, "memory_read", {"id": "possession/none-such"})
    assert "記憶が見つかりません" in message


@pytest.mark.anyio
async def test_trailing_newline_id_is_rejected_as_bad_name(client: Client) -> None:
    """末尾に改行のある id は「見つからない」ではなく名前の規則違反になる。"""
    cases: list[tuple[str, dict[str, Any]]] = [
        ("memory_read", {"id": "possession/abc\n"}),
        ("memory_save", {**WASHER, "id": "possession/abc\n"}),
    ]
    for tool, args in cases:
        assert "名前は" in await _call_error(client, tool, args)


@pytest.mark.anyio
async def test_search_empty_category_means_all(client: Client) -> None:
    await _call(client, "memory_save", WASHER)
    assert "washing-machine" in await _call(
        client, "memory_search", {"query": "", "category": ""}
    )


@pytest.mark.anyio
async def test_search_tool_description_mentions_empty_query(client: Client) -> None:
    tools = {t.name: t for t in (await client.list_tools()).tools}
    assert "キーワードが空なら" in (tools["memory_search"].description or "")


@pytest.mark.anyio
async def test_overview_reports_skipped_files(client: Client, memory_dir: Path) -> None:
    await _call(client, "memory_save", WASHER)
    (memory_dir / "possession" / "Bad_Name.md").write_text(
        "---\ntitle: t\nsummary: s\n---\n", encoding="utf-8"
    )
    (memory_dir / "possession" / "good-hand.md").write_text(
        "---\ntitle: 手書き\nsummary: 手で置いた記憶\n---\n", encoding="utf-8"
    )
    # 保存を挟まずに呼んでも、手で置いたファイルが反映される
    overview = await _call(client, "memory_overview")
    assert "possession/Bad_Name.md" in overview.split("## 読めなかったファイル", 1)[1]
    assert "- [possession/good-hand] 手書き：手で置いた記憶" in overview


# ---- instructions ----
# 指示の箇条ごとに、なくなってはいけない言葉。箇条と同じ順に並べる
KEY_PHRASES = [
    ["memory_overview を呼"],
    ["memory_search か memory_read で詳細を確かめてから答える"],
    ["聞かずに memory_save で保存", "〇〇を記憶しました"],
    ["memory_read で中身を確かめてから使う"],
    ["id に「分類/英数字の名前」"],
    ["利用者が手で書いたファイルなので上書きしない"],
    ["新しく作らずに既存の記憶を"],
    ["links で関係する持ち物の記憶とつなぐ"],
    ["memory_tidy_candidates で組を見て"],
    ["memory_restore で前の版に戻す", "どの版に戻すかを利用者に確かめる"],
    ["その理由を利用者に伝える"],
    ["パスワード、カード番号、口座番号、マイナンバー", "秘密情報は保存しない"],
]


@pytest.mark.anyio
async def test_instructions_are_sent_to_the_client(client: Client) -> None:
    instructions = client.instructions
    assert instructions is not None
    assert instructions == INSTRUCTIONS


def test_every_instruction_has_its_key_phrases() -> None:
    """指示の箇条がすべてそろっていて、大事な言葉が欠けていないことを確かめる。"""
    bullets = [line for line in INSTRUCTIONS.splitlines() if line.startswith("- ")]
    assert len(bullets) == len(KEY_PHRASES)  # 箇条を増やしたら KEY_PHRASES にも足す
    for bullet, phrases in zip(bullets, KEY_PHRASES, strict=True):
        for phrase in phrases:
            assert phrase in bullet, phrase


def test_instructions_ask_for_alphanumeric_id_on_new_save() -> None:
    assert "新しく保存するときは、id に" in INSTRUCTIONS
    example = re.search(r"例：([a-z]+/[a-z0-9-]+)", INSTRUCTIONS)
    assert example is not None
    assert example.group(1) == "possession/washing-machine"
    assert "半角英小文字・数字・ハイフン" in INSTRUCTIONS


# ---- 記憶フォルダの指定 ----
def test_memory_dir_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """AI_MEMORY_DIR を優先し、なければ（空でも）ホームフォルダの .ai-memory を使う。"""
    for name in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    default = tmp_path / "home" / ".ai-memory"
    monkeypatch.setenv(ENV_MEMORY_DIR, str(tmp_path / "m"))
    assert memory_dir_from_env() == tmp_path / "m"
    monkeypatch.setenv(ENV_MEMORY_DIR, "  ")
    assert memory_dir_from_env() == default
    monkeypatch.delenv(ENV_MEMORY_DIR)
    assert memory_dir_from_env() == default


def test_server_module_uses_only_store() -> None:
    """依存のルール：server は ai_memory の中では store だけを使う。"""
    source = Path(server_module.__file__).read_text(encoding="utf-8")
    imports = set(re.findall(r"^from (ai_memory\.\w+) import", source, re.MULTILINE))
    assert imports == {"ai_memory.store"}


@pytest.mark.anyio
async def test_python_m_ai_memory_over_stdio(tmp_path: Path) -> None:
    """`python -m ai_memory` を起動し、AI_MEMORY_DIR のフォルダに保存されることを確かめる。"""
    memory_dir = tmp_path / "stdio-memories"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "ai_memory"],
        env={ENV_MEMORY_DIR: str(memory_dir)},
        cwd=str(tmp_path),
    )
    async with Client(params) as c:
        assert {t.name for t in (await c.list_tools()).tools} == TOOLS
        await _call(c, "memory_save", WASHER)
    assert (memory_dir / "possession" / "washing-machine.md").exists()


@pytest.mark.anyio
async def test_default_folder_over_stdio(tmp_path: Path) -> None:
    """場所を指定せずに起動すると、ホームフォルダの .ai-memory に保存する。"""
    home = tmp_path / "home"
    home.mkdir()
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "ai_memory"],
        env={"USERPROFILE": str(home), "HOME": str(home)},
        cwd=str(tmp_path),
    )
    async with Client(params) as c:
        await _call(c, "memory_save", WASHER)
    assert (home / ".ai-memory" / "possession" / "washing-machine.md").exists()


# ---- 履歴 ----
@pytest.mark.anyio
async def test_history_and_restore_tools(client: Client) -> None:
    await _call(client, "memory_save", WASHER)
    await _call(client, "memory_save", {**WASHER, "summary": "NA-LX129D に買い替え"})
    await _call(client, "memory_delete", {"id": "possession/washing-machine"})

    history = await _call(client, "memory_history", {"id": "possession/washing-machine"})
    lines = history.splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("- 版 3｜") and "削除" in lines[0] and "削除済み" in lines[0]
    assert lines[2].startswith("- 版 1｜") and "保存" in lines[2]

    restored = await _call(
        client, "memory_restore", {"id": "possession/washing-machine", "version": 1}
    )
    assert restored == "版 1 に戻しました: possession/washing-machine"
    detail = await _call(client, "memory_read", {"id": "possession/washing-machine"})
    assert "summary: パナソニック NA-LX129C" in detail
    history = await _call(client, "memory_history", {"id": "possession/washing-machine"})
    first = history.splitlines()[0]
    assert first.startswith("- 版 4｜") and first.endswith("｜元に戻す（v1 の内容へ）")


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "args", "message"),
    [
        ("memory_history", {"id": "possession/none-such"}, "履歴がありません"),
        ("memory_history", {"id": "../x/y"}, "id は"),
        ("memory_restore", {"id": "possession/washing-machine", "version": 9}, "版 9 はありません"),
        ("memory_restore", {"id": "possession/washing-machine", "version": 2}, "削除した時点"),
    ],
)
async def test_history_tools_bad_input(
    client: Client, tool: str, args: dict[str, Any], message: str
) -> None:
    await _call(client, "memory_save", WASHER)
    await _call(client, "memory_delete", {"id": "possession/washing-machine"})
    assert message in await _call_error(client, tool, args)


@pytest.mark.anyio
async def test_save_without_git_reports_missing_history(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    result = await _call(client, "memory_save", WASHER)
    assert result.startswith("保存しました: possession/washing-machine\n（履歴を残せなかった: ")
    assert "git が見つかりません" in result


@pytest.mark.anyio
async def test_overwrite_without_git_reports_the_kept_copy(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _call(client, "memory_save", WASHER)
    monkeypatch.setenv("PATH", "")
    result = await _call(client, "memory_save", {**WASHER, "summary": "AB-9999"})
    assert "_archive/possession/washing-machine.md に写しを残しました" in result


def test_instructions_say_save_may_refuse_secrets() -> None:
    assert "秘密情報らしき文字列が含まれている" in INSTRUCTIONS
    assert "値そのものを利用者に言い直さない" in INSTRUCTIONS


def test_instructions_mention_history_tools() -> None:
    assert "memory_history" in INSTRUCTIONS
    assert "memory_restore" in INSTRUCTIONS
    assert "履歴を残せなかった" in INSTRUCTIONS


@pytest.mark.anyio
async def test_restore_to_same_content_reports_already(client: Client) -> None:
    await _call(client, "memory_save", WASHER)
    result = await _call(
        client, "memory_restore", {"id": "possession/washing-machine", "version": 1}
    )
    assert result.startswith("すでにその内容です（版 1 と今が同じなので何もしていません）")
    history = await _call(client, "memory_history", {"id": "possession/washing-machine"})
    assert len(history.splitlines()) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("version", [True, 1.0, "1"])
async def test_restore_tool_accepts_only_integer_version(
    client: Client, version: object
) -> None:
    """MCP の型変換で true や 1.0、"1" が版 1 にならない。"""
    await _call(client, "memory_save", WASHER)
    await _call(client, "memory_save", {**WASHER, "summary": "NA-LX129D に買い替え"})
    await _call_error(
        client, "memory_restore", {"id": "possession/washing-machine", "version": version}
    )
    history = await _call(client, "memory_history", {"id": "possession/washing-machine"})
    assert len(history.splitlines()) == 2  # 戻していない


@pytest.mark.anyio
async def test_save_over_unreadable_hand_file_is_an_error(
    client: Client, memory_dir: Path
) -> None:
    await _call(client, "memory_save", WASHER)  # 記憶フォルダを作る
    hand = memory_dir / "knowledge" / "hand.md"
    hand.parent.mkdir(parents=True, exist_ok=True)
    hand.write_text("手書きの大事なメモ", encoding="utf-8")
    text = await _call_error(client, "memory_save", {
        "title": "新しい", "category": "knowledge", "summary": "s", "id": "knowledge/hand"})
    assert "手書きの中身が消える" in text and "別の id" in text
    assert hand.read_text(encoding="utf-8") == "手書きの大事なメモ"
