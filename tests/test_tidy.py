"""記憶の整理のテスト（偽の埋め込みで試す）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ai_memory.store import TIDY_DISMISSED_FILE, MemoryStore, MemoryStoreError
from ai_memory.vectors import EmbedderUnavailable

AXES = {
    "洗濯機": [1.0, 0.0, 0.0],
    "ランドリー": [0.98, 0.2, 0.0],  # 洗濯機とほぼ同じ向き（類似度 0.98）
    "冷蔵庫": [0.7, 0.0, 0.7],  # 洗濯機ともコーヒーとも 0.71
    "コーヒー": [0.0, 0.0, 1.0],
}


class FakeEmbedder:
    model = "fake"

    def __init__(self) -> None:
        self.calls = 0
        self.down = False

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self.down:
            raise EmbedderUnavailable("Ollama に接続できなかった")
        self.calls += 1
        out = []
        for text in texts:
            vec = [0.0, 0.0, 0.0]
            for word, axis in AXES.items():
                if word in text:
                    vec = [a + b for a, b in zip(vec, axis, strict=True)]
            out.append(vec)
        return out


@pytest.fixture
def fake() -> FakeEmbedder:
    return FakeEmbedder()


@pytest.fixture
def store(tmp_path: Path, fake: FakeEmbedder) -> MemoryStore:
    s = MemoryStore(tmp_path / "memories", embedder=fake)
    s.save(title="洗濯機", category="possession", summary="s", memory_id="possession/washer")
    s.save(title="ランドリー", category="possession", summary="s", memory_id="possession/laundry")
    s.save(title="冷蔵庫", category="possession", summary="s", memory_id="possession/fridge")
    s.save(title="コーヒー", category="preference", summary="s", memory_id="preference/coffee")
    return s


def test_only_close_pairs_are_candidates(store: MemoryStore) -> None:
    result = store.tidy_candidates()
    assert [(p.a, p.b) for p in result.pairs] == [("possession/laundry", "possession/washer")]
    assert result.pairs[0].score >= 0.8
    assert result.note is None


def test_dismissed_pairs_never_return(store: MemoryStore, tmp_path: Path) -> None:
    store.tidy_dismiss("possession/washer", "possession/laundry")  # 順番は問わない
    assert store.tidy_candidates().pairs == []
    again = MemoryStore(store.root, embedder=FakeEmbedder())  # 別のプロセスでも
    assert again.tidy_candidates().pairs == []
    data = json.loads((store.root / TIDY_DISMISSED_FILE).read_text(encoding="utf-8"))
    assert data == {"pairs": [["possession/laundry", "possession/washer"]]}


def test_dismiss_rejects_unknown_or_same_ids(store: MemoryStore) -> None:
    with pytest.raises(MemoryStoreError):
        store.tidy_dismiss("possession/washer", "possession/none")
    with pytest.raises(MemoryStoreError):
        store.tidy_dismiss("possession/washer", "possession/washer")


def test_broken_dismissed_file_is_ignored(store: MemoryStore) -> None:
    (store.root / TIDY_DISMISSED_FILE).write_text("not json", encoding="utf-8")
    assert len(store.tidy_candidates().pairs) == 1


def test_no_candidates_without_ollama(store: MemoryStore, fake: FakeEmbedder) -> None:
    fake.down = True
    (store.root / ".vectors.json").unlink(missing_ok=True)
    result = store.tidy_candidates()
    assert result.pairs == []
    assert result.note is not None and "整理の候補は出せない" in result.note
    s = MemoryStore(store.root)  # 埋め込みなし
    assert s.tidy_candidates().pairs == []


def test_cached_mode_never_calls_embedder(store: MemoryStore, fake: FakeEmbedder) -> None:
    assert store.tidy_candidates(refresh_vectors=False).pairs == []  # まだ埋め込みがない
    store.tidy_candidates()
    fake.calls = 0
    fake.down = True
    assert len(store.tidy_candidates(refresh_vectors=False).pairs) == 1
    assert fake.calls == 0


def test_changed_memory_is_not_counted_from_stale_cache(store: MemoryStore) -> None:
    store.tidy_candidates()
    store.save(title="コーヒー豆", category="possession", summary="s",
               memory_id="possession/laundry")
    assert store.tidy_candidates(refresh_vectors=False).pairs == []


def test_merging_by_delete_removes_the_pair(store: MemoryStore) -> None:
    assert len(store.tidy_candidates().pairs) == 1
    store.delete("possession/laundry")
    assert store.tidy_candidates().pairs == []
    assert store.tidy_candidates(refresh_vectors=False).pairs == []


def test_pair_titles_are_included(store: MemoryStore) -> None:
    pair = store.tidy_candidates().pairs[0]
    assert (pair.title_a, pair.title_b) == ("ランドリー", "洗濯機")


@pytest.mark.slow
def test_overview_count_is_fast_enough(tmp_path: Path) -> None:
    """記憶 300 件（bge-m3 と同じ 1024 次元）でも、概要の候補の数は 2 秒以内に出る。"""
    import random
    import time

    from ai_memory.store import _embedding_text
    from ai_memory.vectors import VectorCache, content_hash

    s = MemoryStore(tmp_path / "m", embedder=FakeEmbedder())
    rng = random.Random(0)  # noqa: S311  テスト用の決まった乱数（暗号には使わない）
    items = {}
    for i in range(300):
        s.save(title=f"t{i}", category="knowledge", summary="s", memory_id=f"knowledge/k{i}")
        stored = s.read(f"knowledge/k{i}")
        items[stored.id] = (content_hash(_embedding_text(stored)),
                            [rng.uniform(-1, 1) for _ in range(1024)])
    (s.root / ".vectors.json").write_text(VectorCache("fake", items).to_json(), encoding="utf-8")
    start = time.perf_counter()
    s.tidy_candidates(refresh_vectors=False)
    assert time.perf_counter() - start < 2.0


# ---- サーバー ----
@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _call(memory_dir: Path, embedder: FakeEmbedder, calls: list[tuple[str, dict[str, str]]]
                ) -> list[str]:
    from mcp import Client
    from mcp_types import CallToolResult, TextContent

    from ai_memory.server import build_server

    out = []
    async with Client(build_server(memory_dir, embedder=embedder)) as client:
        for name, args in calls:
            result = await client.call_tool(name, args)
            assert isinstance(result, CallToolResult)
            block = result.content[0]
            assert isinstance(block, TextContent)
            assert not result.is_error, block.text
            out.append(block.text)
    return out


def _saves() -> list[tuple[str, dict[str, str]]]:
    return [
        ("memory_save", {"title": t, "category": "possession", "summary": "s", "id": i})
        for t, i in [("洗濯機", "possession/washer"), ("ランドリー", "possession/laundry")]
    ]


@pytest.mark.anyio
async def test_overview_shows_candidate_count_only_when_present(tmp_path: Path) -> None:
    fake = FakeEmbedder()
    out = await _call(tmp_path / "m", fake, [
        *_saves(),
        ("memory_overview", {}),  # まだ埋め込みがないので出ない
        ("memory_tidy_candidates", {}),
        ("memory_overview", {}),
        ("memory_tidy_dismiss", {"id1": "possession/washer", "id2": "possession/laundry"}),
        ("memory_overview", {}),
        ("memory_tidy_candidates", {}),
    ])
    assert "整理の候補" not in out[2]
    assert "[possession/laundry] ランドリー ↔ [possession/washer] 洗濯機（類似度" in out[3]
    tail = "整理の候補が 1 組あります（memory_tidy_candidates で確かめる）。"
    assert out[4].rstrip().endswith(tail)
    assert "候補から外しました" in out[5]
    assert "整理の候補" not in out[6]
    assert out[7] == "整理の候補はありません。"


@pytest.mark.anyio
async def test_tidy_tool_reports_when_ollama_is_down(tmp_path: Path) -> None:
    fake = FakeEmbedder()
    fake.down = True
    out = await _call(tmp_path / "m", fake, [*_saves(), ("memory_tidy_candidates", {}),
                                              ("memory_overview", {})])
    assert out[2].startswith("整理の候補はありません。")
    assert "整理の候補は出せない" in out[2]
    assert "整理の候補" not in out[3]


def test_instructions_explain_tidying() -> None:
    from ai_memory.server import INSTRUCTIONS

    assert "memory_tidy_candidates" in INSTRUCTIONS
    assert "memory_tidy_dismiss" in INSTRUCTIONS


@pytest.mark.ollama
def test_real_ollama_tidy_threshold(tmp_path: Path) -> None:
    from ai_memory.vectors import OllamaEmbedder

    s = MemoryStore(tmp_path / "m", embedder=OllamaEmbedder())
    for mid, title, summary in [
        ("possession/washer", "ドラム洗濯機", "ドラム式洗濯機はメーカー AB-1234"),
        ("possession/washer-model", "洗濯機の型番", "うちの洗濯機は AB-1234 のドラム式"),
        ("preference/coffee", "コーヒーの好み", "浅煎りで酸味のあるコーヒーが好き"),
        ("preference/tea", "紅茶の好み", "ストレートの紅茶が好き"),
        ("profile/name", "呼び名", "「たろう」と呼ぶ"),
    ]:
        s.save(title=title, category=mid.split("/")[0], summary=summary, memory_id=mid)
    pairs = [(p.a, p.b) for p in s.tidy_candidates().pairs]
    assert pairs == [("possession/washer", "possession/washer-model")]
