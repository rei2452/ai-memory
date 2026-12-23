"""記憶どうしのつながりのテスト。"""

from __future__ import annotations

from pathlib import Path

import pytest

from ai_memory.store import MemoryStore, MemoryStoreError

WASHER = "possession/washer"
MANUAL = "knowledge/washer-manual"
URL = "https://example.com/manual.pdf"


@pytest.fixture
def store(tmp_path: Path) -> MemoryStore:
    s = MemoryStore(tmp_path / "memories")
    s.save(title="洗濯機", category="possession", summary="型番 AB-1234", memory_id=WASHER)
    return s


def test_links_roundtrip(store: MemoryStore) -> None:
    store.save(title="洗濯機の説明書", category="knowledge", summary="槽洗浄の手順",
               memory_id=MANUAL, links=[WASHER, URL, WASHER, " "])
    assert store.read(MANUAL).links == [WASHER, URL]  # 重なりと空は除く
    again = MemoryStore(store.root)
    assert again.read(MANUAL).links == [WASHER, URL]


def _files(store: MemoryStore) -> list[str]:
    return sorted(str(p.relative_to(store.root)) for p in store.root.rglob("*.md"))


@pytest.mark.parametrize(
    "bad",
    ["possession/Washer", "nocategory", "possession/../x", "unknown/x", "http://a b", "http://",
     "https://", "\ud800x", "http://["],
)
@pytest.mark.parametrize("memory_id", [MANUAL, None])
def test_invalid_links_are_rejected_without_leaving_files(
    store: MemoryStore, bad: str, memory_id: str | None
) -> None:
    before = _files(store)
    with pytest.raises(MemoryStoreError):
        store.save(title="説明書", category="knowledge", summary="s", memory_id=memory_id,
                   links=[bad])
    assert _files(store) == before


def test_self_link_to_new_reserved_id_leaves_no_file(store: MemoryStore) -> None:
    before = _files(store)
    with pytest.raises(MemoryStoreError):  # 確保される id（knowledge/manual）と同じ先につなぐ
        store.save(title="manual", category="knowledge", summary="s", links=["knowledge/manual"])
    assert _files(store) == before


def test_self_link_is_rejected(store: MemoryStore) -> None:
    with pytest.raises(MemoryStoreError):
        store.save(title="t", category="possession", summary="s", memory_id=WASHER,
                   links=[WASHER])


def test_secret_in_link_is_rejected(store: MemoryStore) -> None:
    with pytest.raises(MemoryStoreError):
        store.save(title="t", category="knowledge", summary="s", memory_id=MANUAL,
                   links=["https://example.com/?card=4111111111111111"])


def test_links_kept_when_omitted_and_cleared_with_empty_list(store: MemoryStore) -> None:
    store.save(title="t", category="knowledge", summary="s", memory_id=MANUAL, links=[WASHER])
    store.save(title="t2", category="knowledge", summary="s2", memory_id=MANUAL)
    assert store.read(MANUAL).links == [WASHER]
    store.save(title="t3", category="knowledge", summary="s3", memory_id=MANUAL, links=[])
    assert store.read(MANUAL).links == []


def test_missing_target_title_is_none(store: MemoryStore) -> None:
    store.save(title="t", category="knowledge", summary="s", memory_id=MANUAL,
               links=["possession/fridge", URL, WASHER])
    out = store.links(MANUAL).outgoing
    assert [(o.target, o.title, o.is_url) for o in out] == [
        ("possession/fridge", None, False), (URL, None, True), (WASHER, "洗濯機", False)
    ]


def test_backlinks_follow_deletion(store: MemoryStore) -> None:
    store.save(title="説明書", category="knowledge", summary="s", memory_id=MANUAL,
               links=[WASHER])
    assert store.links(WASHER).backlinks == [(MANUAL, "説明書")]
    store.delete(MANUAL)
    assert store.links(WASHER).backlinks == []


def test_file_without_links_keeps_old_format(store: MemoryStore) -> None:
    text = (store.root / "possession" / "washer.md").read_text(encoding="utf-8")
    assert "links" not in text


def test_overview_does_not_show_links(store: MemoryStore) -> None:
    store.save(title="説明書", category="knowledge", summary="s", memory_id=MANUAL,
               links=[WASHER, URL])
    overview = store.overview()
    assert URL not in overview
    assert overview.count(WASHER) == 1  # 洗濯機自身の行だけ


def test_hand_written_links_are_kept_when_omitted(store: MemoryStore) -> None:
    path = store.root / "knowledge" / "hand.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\nid: knowledge/hand\ntitle: h\nsummary: s\n"
                    "links: [Bad/Id, knowledge/hand, possession/washer]\n---\n", encoding="utf-8")
    store.save(title="h2", category="knowledge", summary="s2", memory_id="knowledge/hand")
    assert store.read("knowledge/hand").links == ["Bad/Id", "knowledge/hand", "possession/washer"]
    out = store.links("knowledge/hand").outgoing
    assert [(o.target, o.title) for o in out] == [("Bad/Id", None), (WASHER, "洗濯機")]
    assert store.links(WASHER).backlinks == [("knowledge/hand", "h2")]


# ---- サーバー ----
@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_server_read_shows_links_and_backlinks(tmp_path: Path) -> None:
    from mcp import Client
    from mcp_types import CallToolResult, TextContent

    from ai_memory.server import build_server

    async def call(client: Client, name: str, args: dict[str, object]) -> str:
        result = await client.call_tool(name, args)
        assert isinstance(result, CallToolResult)
        block = result.content[0]
        assert isinstance(block, TextContent)
        assert not result.is_error, block.text
        return block.text

    async with Client(build_server(tmp_path / "m")) as client:
        await call(client, "memory_save", {"title": "洗濯機", "category": "possession",
                                           "summary": "s", "id": WASHER})
        await call(client, "memory_save", {"title": "説明書", "category": "knowledge",
                                           "summary": "s", "id": MANUAL,
                                           "links": [WASHER, URL, "possession/fridge"]})
        manual = await call(client, "memory_read", {"id": MANUAL})
        washer = await call(client, "memory_read", {"id": WASHER})
        result = await client.call_tool("memory_save", {
            "title": "t", "category": "knowledge", "summary": "s", "id": "knowledge/x",
            "links": ["Bad/Id"]})
    expected = (
        f"\n\nつながり：\n- [{WASHER}] 洗濯機\n- {URL}\n- [possession/fridge]（見つからない）"
    )
    assert expected in manual
    assert f"\n\nこの記憶につながっている記憶：\n- [{MANUAL}] 説明書" in washer
    assert "つながり：" not in washer
    assert result.is_error


def test_instructions_mention_links() -> None:
    from ai_memory.server import INSTRUCTIONS

    assert "links" in INSTRUCTIONS


def test_read_tool_description_mentions_links(tmp_path: Path) -> None:
    from ai_memory.server import build_server

    server = build_server(tmp_path / "m")
    tools = {t.name: t for t in server._tool_manager.list_tools()}
    assert "つながり" in (tools["memory_read"].description or "")
