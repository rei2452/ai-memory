"""記憶ファイルの読み書きの、間違えやすい場面のテスト（手書きのファイルなど）。"""

from pathlib import Path

import pytest

from ai_memory.store import MemoryStore, MemoryStoreError


@pytest.fixture
def store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(tmp_path / "memories")


def _write(store: MemoryStore, rel: str, text: str) -> None:
    path = store.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# 書けない文字を含む新規保存は MemoryStoreError になり、空ファイルを残さない
@pytest.mark.parametrize("field", ["title", "summary", "body", "tags"])
def test_unencodable_text_rejected_without_leftover(store: MemoryStore, field: str) -> None:
    args: dict[str, object] = {"title": "Washer", "summary": "s", "body": "b", "tags": ["t"]}
    args[field] = ["\ud800"] if field == "tags" else "\ud800"
    with pytest.raises(MemoryStoreError):
        store.save(category="possession", **args)  # type: ignore[arg-type]
    folder = store.root / "possession"
    assert not folder.exists() or list(folder.iterdir()) == []


def test_reserved_file_removed_when_write_fails(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(path: Path, text: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(MemoryStore, "_atomic_write", staticmethod(fail))
    with pytest.raises(OSError):
        store.save(title="Washer", category="possession", summary="s")
    assert not (store.root / "possession" / "washer.md").exists()


# 手書きファイルの空の値は 'None' にならない。created は保存日で埋まる
def test_null_values_become_empty(store: MemoryStore) -> None:
    _write(store, "knowledge/nul.md", "---\ntitle: t\nsummary: s\ncreated:\nupdated: ~\n---\n")
    mem = store.read("knowledge/nul")
    assert (mem.created, mem.updated) == ("", "")
    saved = store.save(title="t", category="knowledge", summary="s", memory_id="knowledge/nul")
    assert saved.created == saved.updated != "None"


def test_null_title_and_summary_are_not_none_string(store: MemoryStore) -> None:
    _write(store, "knowledge/nul.md", "---\ntitle:\nsummary:\ntags: [a, ~]\n---\n")
    mem = store.read("knowledge/nul")
    assert (mem.title, mem.summary, mem.tags) == ("", "", ["a"])


# 閉じの --- の後に改行がないファイルも読める
@pytest.mark.parametrize(
    "text", ["---\ntitle: t\nsummary: s\n---", "---\r\ntitle: t\r\nsummary: s\r\n---"]
)
def test_closing_fence_without_newline(store: MemoryStore, text: str) -> None:
    (store.root / "knowledge").mkdir()
    (store.root / "knowledge" / "x.md").write_bytes(text.encode())
    mem = store.read("knowledge/x")
    assert (mem.title, mem.body) == ("t", "")


# tags の None は捨てる
def test_none_tag_dropped_on_save(store: MemoryStore) -> None:
    mem = store.save(title="t", category="knowledge", summary="s",
                     tags=[None, "a"], memory_id="knowledge/x")  # type: ignore[list-item]
    assert mem.tags == ["a"]
    assert "None" not in (store.root / "knowledge" / "x.md").read_text(encoding="utf-8")


# 名前の規則に合わないファイルや壊れたファイルは、概要の末尾で知らせる
def test_skipped_files_listed_at_end_of_overview(store: MemoryStore) -> None:
    store.save(title="洗濯機", category="possession", summary="s",
               memory_id="possession/washing-machine")
    _write(store, "possession/Washer_Memo.md", "---\ntitle: t\nsummary: s\n---\n")
    _write(store, "knowledge/broken.md", "no frontmatter")
    index = store.rebuild_index()
    tail = index.split("## 読めなかったファイル", 1)[1]
    assert "possession/Washer_Memo.md" in tail
    assert "knowledge/broken.md" in tail
    assert "[possession/washing-machine]" not in tail
    assert [h.id for h in store.search("")] == ["possession/washing-machine"]
    assert {rel for rel, _ in store.skipped_files()} == {
        "possession/Washer_Memo.md", "knowledge/broken.md"
    }


def test_overview_reflects_hand_written_file_without_save(store: MemoryStore) -> None:
    store.overview()
    _write(store, "knowledge/hand.md", "---\ntitle: 手書き\nsummary: s\n---\n")
    _write(store, "knowledge/Bad.md", "---\ntitle: t\nsummary: s\n---\n")
    overview = store.overview()
    assert "[knowledge/hand] 手書き" in overview
    assert "knowledge/Bad.md" in overview


def test_trailing_newline_name_rejected(store: MemoryStore) -> None:
    with pytest.raises(MemoryStoreError, match="名前は"):
        store.read("possession/abc\n")


@pytest.mark.parametrize(("tags", "expected"), [(5, ["5"]), ("x", ["x"]), (None, [])])
def test_scalar_tags_still_accepted(store: MemoryStore, tags: object, expected: list[str]) -> None:
    mem = store.save(title="t", category="knowledge", summary="s",
                     tags=tags, memory_id="knowledge/q")  # type: ignore[arg-type]
    assert mem.tags == expected


def test_empty_reserved_file_not_reported(store: MemoryStore) -> None:
    _write(store, "knowledge/reserved.md", "")
    assert store.skipped_files() == []


def test_no_skipped_section_when_all_readable(store: MemoryStore) -> None:
    store.save(title="t", category="knowledge", summary="s", memory_id="knowledge/x")
    assert "読めなかったファイル" not in store.overview()
