"""壊れたファイルや変わった入力があっても、記憶の読み書きが崩れないことのテスト。"""

from pathlib import Path

import pytest

from ai_memory.store import INDEX_FILE, MemoryStore, MemoryStoreError

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def store(tmp_path: Path) -> MemoryStore:
    s = MemoryStore(tmp_path / "memories")
    s.save(title="洗濯機", category="possession", summary="NA-LX129C",
           memory_id="possession/washing-machine")
    return s


def _memory_lines(index: str) -> list[str]:
    return [line for line in index.splitlines() if line.startswith("- [")]


# 壊れたファイルがあっても一覧・検索・概要が止まらない
@pytest.mark.parametrize(
    "content",
    [
        "---\ntitle: [unclosed\n---\n本文\n".encode(),
        "---\ntitle: 冷蔵庫\nsummary: 型番\n---\n本文\n".encode("shift_jis"),
        b"",
        b"no frontmatter",
    ],
)
def test_broken_file_does_not_stop_listing(store: MemoryStore, content: bytes) -> None:
    (store.root / "knowledge").mkdir(exist_ok=True)
    (store.root / "knowledge" / "bad.md").write_bytes(content)
    assert [h.id for h in store.search("洗濯機")] == ["possession/washing-machine"]
    assert "洗濯機" in store.rebuild_index()
    store.save(title="エアコン", category="possession", summary="X", memory_id="possession/ac")
    assert "エアコン" in (store.root / INDEX_FILE).read_text(encoding="utf-8")
    with pytest.raises(MemoryStoreError):
        store.read("knowledge/bad")


# 改行で index.md に偽の行を混ぜられない
def test_newlines_in_fields_keep_index_one_line_per_memory(store: MemoryStore) -> None:
    store.save(
        title="t\n## 偽見出し", category="profile", summary="s\r\n- [profile/x] 偽",
        tags=["a\nb"], memory_id="profile/inject",
    )
    index = store.overview()
    assert "\n## 偽見出し" not in index
    assert "\n- [profile/x]" not in index
    assert len(_memory_lines(index)) == 2
    mem = store.read("profile/inject")
    assert mem.title == "t ## 偽見出し"
    assert mem.tags == ["a b"]


def test_hand_written_multiline_title_stays_one_line_in_index(store: MemoryStore) -> None:
    (store.root / "profile").mkdir(exist_ok=True)
    (store.root / "profile" / "hand.md").write_text(
        "---\ntitle: |\n  一行目\n  ## 偽\nsummary: s\n---\n", encoding="utf-8"
    )
    index = store.rebuild_index()
    assert "\n## 偽" not in index
    assert len(_memory_lines(index)) == 2


# 記憶の実データはコードのリポジトリに入れない
def test_gitignore_excludes_memories() -> None:
    lines = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "memories/" in [line.strip() for line in lines]


# 新規 id は排他的に確保される
def test_new_id_skips_file_created_by_another_process(store: MemoryStore) -> None:
    (store.root / "preference").mkdir(exist_ok=True)
    (store.root / "preference" / "coffee.md").write_bytes(b"")  # 他プロセスが確保済み
    mem = store.save(title="Coffee", category="preference", summary="浅煎り")
    assert mem.id == "preference/coffee-2"


# タグの型のゆれ
def test_hand_written_string_tag_is_one_tag(store: MemoryStore) -> None:
    (store.root / "possession" / "tv.md").write_text(
        "---\ntitle: テレビ\nsummary: s\ntags: 家電\n---\n", encoding="utf-8"
    )
    assert store.read("possession/tv").tags == ["家電"]


def test_non_string_tags_are_converted(store: MemoryStore) -> None:
    mem = store.save(title="x", category="knowledge", summary="s",
                     tags=[1, None, " ", "a"], memory_id="knowledge/x")  # type: ignore[list-item]
    assert mem.tags == ["1", "a"]  # 空の値（None）は捨てる


# 本文の正規化（改行を LF に、末尾の空白を除く）
def test_body_newlines_normalized(store: MemoryStore) -> None:
    store.save(title="x", category="knowledge", summary="s",
               body="\n先頭改行\r\n末尾\r\n\n", memory_id="knowledge/x")
    assert store.read("knowledge/x").body == "\n先頭改行\n末尾"


# 空のキーワードは分類内の全件
def test_empty_query_returns_all_in_category(store: MemoryStore) -> None:
    store.save(title="呼び名", category="profile", summary="たろう", memory_id="profile/name")
    assert {h.id for h in store.search("")} == {"possession/washing-machine", "profile/name"}
    assert [h.id for h in store.search("  ", category="profile")] == ["profile/name"]


# BOM 付き UTF-8 も読める
def test_utf8_bom_file_is_listed(store: MemoryStore) -> None:
    (store.root / "possession" / "bom.md").write_bytes(
        "\ufeff---\r\ntitle: 冷蔵庫\r\nsummary: s\r\n---\r\n本文\r\n".encode()
    )
    mem = store.read("possession/bom")
    assert (mem.title, mem.body) == ("冷蔵庫", "本文")
    assert "possession/bom" in [m.id for m in store.list_all()]


# 壊れた既存ファイルは直せる。ただし手書きの中身を消さないよう、そのまま上書きは
# せず、アーカイブへ移してから同じ id で保存し直す
def test_save_over_broken_file_repairs_it(store: MemoryStore) -> None:
    (store.root / "knowledge").mkdir(exist_ok=True)
    (store.root / "knowledge" / "brk.md").write_text("broken", encoding="utf-8")
    with pytest.raises(MemoryStoreError, match="手書きの中身が消える"):
        store.save(title="直した", category="knowledge", summary="s", memory_id="knowledge/brk")
    assert (store.root / "knowledge" / "brk.md").read_text(encoding="utf-8") == "broken"
    archived = store.delete("knowledge/brk")
    mem = store.save(title="直した", category="knowledge", summary="s", memory_id="knowledge/brk")
    assert store.read("knowledge/brk").title == "直した"
    assert mem.created == mem.updated
    assert (store.root / archived.path).read_text(encoding="utf-8") == "broken"
