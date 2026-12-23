from datetime import date
from pathlib import Path

import pytest

from ai_memory.store import ARCHIVE_DIR, INDEX_FILE, Memory, MemoryStore, MemoryStoreError

D1 = date(2026, 12, 1)
D2 = date(2026, 12, 21)


@pytest.fixture
def store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(tmp_path / "memories")


def _washer(store: MemoryStore, **kw: object) -> Memory:
    args: dict[str, object] = dict(
        title="洗濯機",
        category="possession",
        summary="パナソニック NA-LX129C（ドラム式）",
        body="2024年購入。槽洗浄は月1回。",
        tags=["家電", "洗濯"],
        memory_id="possession/washing-machine",
        today=D1,
    )
    args.update(kw)
    return store.save(**args)  # type: ignore[arg-type]


def test_save_then_read_roundtrip(store: MemoryStore) -> None:
    _washer(store)
    mem = store.read("possession/washing-machine")
    assert mem.title == "洗濯機"
    assert mem.summary == "パナソニック NA-LX129C（ドラム式）"
    assert mem.body == "2024年購入。槽洗浄は月1回。"
    assert mem.tags == ["家電", "洗濯"]
    assert mem.created == "2026-12-01"
    assert mem.updated == "2026-12-01"


def test_file_is_utf8_markdown_with_frontmatter(store: MemoryStore) -> None:
    _washer(store)
    raw = (store.root / "possession" / "washing-machine.md").read_bytes().decode("utf-8")
    assert raw.startswith("---\n")
    assert "title: 洗濯機" in raw
    assert "2024年購入" in raw


def test_save_with_id_overwrites_keeps_created(store: MemoryStore) -> None:
    _washer(store)
    _washer(store, summary="パナソニック NA-LX129C 右開き", today=D2)
    mem = store.read("possession/washing-machine")
    assert mem.summary == "パナソニック NA-LX129C 右開き"
    assert mem.created == "2026-12-01"
    assert mem.updated == "2026-12-21"
    assert len(list((store.root / "possession").glob("*.md"))) == 1


def test_save_without_id_creates_new_unique_ids(store: MemoryStore) -> None:
    a = store.save(title="Coffee taste", category="preference", summary="浅煎りが好き")
    b = store.save(title="Coffee taste", category="preference", summary="酸味が好き")
    assert a.id == "preference/coffee-taste"
    assert b.id == "preference/coffee-taste-2"


def test_save_without_id_japanese_title_gets_valid_id(store: MemoryStore) -> None:
    mem = store.save(title="呼び名", category="profile", summary="たろう と呼ぶ")
    assert mem.id.startswith("profile/")
    assert store.read(mem.id).title == "呼び名"


def test_search_matches_each_field_and_hides_body(store: MemoryStore) -> None:
    _washer(store)
    for q in ["洗濯機", "NA-LX129C", "家電", "槽洗浄", "na-lx129c"]:
        hits = store.search(q)
        assert [h.id for h in hits] == ["possession/washing-machine"], q
    hit = store.search("洗濯機")[0]
    assert not hasattr(hit, "body")


def test_search_requires_all_words_and_filters_category(store: MemoryStore) -> None:
    _washer(store)
    store.save(
        title="家電の好み", category="preference", summary="国産メーカーが好き",
        tags=["家電"], memory_id="preference/appliances",
    )
    assert {h.id for h in store.search("家電")} == {
        "possession/washing-machine", "preference/appliances"
    }
    assert [h.id for h in store.search("家電", category="preference")] == [
        "preference/appliances"
    ]
    assert [h.id for h in store.search("家電 洗濯")] == ["possession/washing-machine"]
    assert store.search("冷蔵庫") == []
    with pytest.raises(MemoryStoreError):
        store.search("家電", category="unknown")


def test_delete_moves_to_archive_and_removes_from_index_and_search(store: MemoryStore) -> None:
    _washer(store)
    moved = store.delete("possession/washing-machine")
    assert moved.path == f"{ARCHIVE_DIR}/possession/washing-machine.md"
    assert (store.root / moved.path).exists()
    assert not (store.root / "possession" / "washing-machine.md").exists()
    assert store.search("洗濯機") == []
    assert "洗濯機" not in store.overview()
    with pytest.raises(MemoryStoreError):
        store.read("possession/washing-machine")


def test_delete_twice_keeps_both_archives(store: MemoryStore) -> None:
    _washer(store)
    store.delete("possession/washing-machine")
    _washer(store)
    moved = store.delete("possession/washing-machine")
    assert moved.path == f"{ARCHIVE_DIR}/possession/washing-machine-2.md"


def test_index_rebuilt_on_save_and_delete(store: MemoryStore) -> None:
    index = store.root / INDEX_FILE
    _washer(store)
    text = index.read_text(encoding="utf-8")
    assert "## 持ち物（possession）" in text
    line = "- [possession/washing-machine] 洗濯機：パナソニック NA-LX129C（ドラム式）（家電, 洗濯）"
    assert line in text
    store.save(title="呼び名", category="profile", summary="たろう", memory_id="profile/name")
    text = index.read_text(encoding="utf-8")
    assert text.index("## プロフィール") < text.index("## 持ち物")
    store.delete("profile/name")
    assert "プロフィール" not in index.read_text(encoding="utf-8")


def test_overview_on_empty_store(store: MemoryStore) -> None:
    assert "まだ記憶はありません" in store.overview()


@pytest.mark.parametrize(
    "bad_id",
    [
        "../evil",
        "possession/../../evil",
        "possession/..",
        "possession/a/b",
        "C:/evil",
        "/etc/passwd",
        "possession/Evil",
        "possession/",
        "unknown/name",
        "possession/a.b",
        "possession\\..\\evil",
    ],
)
def test_bad_ids_rejected_and_nothing_written_outside(
    store: MemoryStore, tmp_path: Path, bad_id: str
) -> None:
    category = bad_id.split("/", 1)[0] if "/" in bad_id else "possession"
    with pytest.raises(MemoryStoreError):
        store.save(title="x", category=category, summary="x", memory_id=bad_id)
    with pytest.raises(MemoryStoreError):
        store.read(bad_id)
    with pytest.raises(MemoryStoreError):
        store.delete(bad_id)
    outside = [p for p in tmp_path.rglob("*") if not p.is_relative_to(store.root)]
    assert [p for p in outside if p != store.root] == []


def test_unknown_category_rejected(store: MemoryStore) -> None:
    with pytest.raises(MemoryStoreError):
        store.save(title="x", category="secret", summary="x")
    assert not (store.root / "secret").exists()


def test_id_category_mismatch_rejected(store: MemoryStore) -> None:
    with pytest.raises(MemoryStoreError):
        store.save(title="x", category="profile", summary="x", memory_id="possession/x")


def test_empty_title_or_summary_rejected(store: MemoryStore) -> None:
    with pytest.raises(MemoryStoreError):
        store.save(title=" ", category="profile", summary="x")
    with pytest.raises(MemoryStoreError):
        store.save(title="x", category="profile", summary="")


def test_no_temp_files_left(store: MemoryStore) -> None:
    _washer(store)
    assert [p.name for p in store.root.rglob(".tmp-*")] == []


def test_malformed_file_is_ignored_in_listing(store: MemoryStore) -> None:
    _washer(store)
    (store.root / "possession" / "broken.md").write_text("no frontmatter", encoding="utf-8")
    assert [m.id for m in store.list_all()] == ["possession/washing-machine"]
    with pytest.raises(MemoryStoreError):
        store.read("possession/broken")


# ---- 読めない手書きファイルを上書きしない ----
_HAND_CASES = {
    "壊れた形式": ("hand.md", "手書きの大事なメモ".encode()),
    "UTF-8 でない": ("hand.md", "手書きのメモ".encode("cp932")),
    "大文字の名前": ("Hand.md", b"---\nid: knowledge/hand\ntitle: t\nsummary: s\n---\n"),
    "大文字の拡張子": ("hand.MD", "手書きのメモ".encode()),
    "両方大文字": ("Hand.Md", "手書きのメモ".encode()),
    "大文字の名前で空": ("Hand.md", b""),
}


@pytest.mark.parametrize("case", list(_HAND_CASES))
def test_save_refuses_to_overwrite_unreadable_hand_file(store: MemoryStore, case: str) -> None:
    name, data = _HAND_CASES[case]
    folder = store.root / "knowledge"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    with pytest.raises(MemoryStoreError, match="手書きの中身が消える"):
        store.save(title="新しい", category="knowledge", summary="s", memory_id="knowledge/hand")
    assert sorted(p.name for p in folder.iterdir()) == [name]
    assert (folder / name).read_bytes() == data


def test_save_overwrites_empty_file(store: MemoryStore) -> None:
    folder = store.root / "knowledge"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "empty.md").write_bytes(b"")
    mem = store.save(title="t", category="knowledge", summary="s", memory_id="knowledge/empty")
    assert store.read("knowledge/empty").summary == "s" and mem.id == "knowledge/empty"


def test_save_still_updates_readable_memory(store: MemoryStore) -> None:
    _washer(store)
    store.save(title="洗濯機", category="possession", summary="買い替えた",
               memory_id="possession/washing-machine")
    assert store.read("possession/washing-machine").summary == "買い替えた"


def test_save_refuses_when_target_is_a_folder(store: MemoryStore) -> None:
    (store.root / "knowledge" / "hand.md").mkdir(parents=True)
    with pytest.raises(MemoryStoreError, match="ファイルではない"):
        store.save(title="t", category="knowledge", summary="s", memory_id="knowledge/hand")
    assert (store.root / "knowledge" / "hand.md").is_dir()
