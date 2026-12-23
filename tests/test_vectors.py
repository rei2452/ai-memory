"""ベクトル検索のテスト（偽の埋め込みで試す。本物の Ollama は -m ollama）。"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ai_memory import store as store_module
from ai_memory.store import MemoryStore
from ai_memory.vectors import (
    VECTORS_FILE,
    EmbedderUnavailable,
    OllamaEmbedder,
    VectorCache,
    cosine,
)

# 言葉ごとの「意味の向き」。文章に含まれる言葉の向きを足したものを埋め込みとする。
AXES = {
    "洗濯": [1.0, 0.0, 0.0, 0.0],
    "ランドリー": [0.9, 0.1, 0.0, 0.0],
    "冷蔵庫": [0.6, 0.0, 0.0, 0.8],
    "週末": [0.0, 1.0, 0.0, 0.0],
    "休み": [0.0, 0.95, 0.05, 0.0],
    "コーヒー": [0.0, 0.0, 1.0, 0.0],
}


class FakeEmbedder:
    model = "fake"

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.down = False

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self.down:
            raise EmbedderUnavailable("Ollama に接続できなかった")
        self.calls.append(list(texts))
        out = []
        for text in texts:
            vec = [0.0, 0.0, 0.0, 0.0]
            for word, axis in AXES.items():
                if word in text:
                    vec = [a + b for a, b in zip(vec, axis, strict=True)]
            out.append(vec if any(vec) else [0.0, 0.0, 0.0, 0.0])
        return out

    def embedded_texts(self) -> list[str]:
        return [t for call in self.calls for t in call]


@pytest.fixture
def fake() -> FakeEmbedder:
    return FakeEmbedder()


@pytest.fixture
def store(tmp_path: Path, fake: FakeEmbedder) -> MemoryStore:
    s = MemoryStore(tmp_path / "memories", embedder=fake)
    s.save(title="ドラム洗濯機", category="possession", summary="型番 AB-1234",
           memory_id="possession/washer")
    s.save(title="冷蔵庫", category="possession", summary="型番 CD-5678",
           memory_id="possession/fridge")
    s.save(title="週末の過ごし方", category="preference", summary="外で過ごすのが好き",
           memory_id="preference/weekend")
    s.save(title="コーヒーの好み", category="preference", summary="浅煎りが好き",
           memory_id="preference/coffee")
    return s


def test_semantic_finds_memory_without_shared_words(store: MemoryStore) -> None:
    result = store.search_detailed("ランドリー")
    assert result.semantic_used
    assert [h.id for h in result.hits][:1] == ["possession/washer"]
    assert result.hits[0].match == "意味"
    assert result.hits[0].score is not None


def test_keyword_hits_first_then_semantic_by_score_without_duplicates(
    store: MemoryStore,
) -> None:
    hits = store.search("洗濯")
    assert hits[0].id == "possession/washer"
    assert hits[0].match == "キーワード"
    assert hits[0].score is None
    rest = hits[1:]
    assert all(h.match == "意味" for h in rest)
    assert [h.id for h in rest][:1] == ["possession/fridge"]
    scores = [h.score for h in rest if h.score is not None]
    assert scores == sorted(scores, reverse=True)
    assert len({h.id for h in hits}) == len(hits)


def test_unrelated_memories_below_threshold_are_not_returned(store: MemoryStore) -> None:
    ids = [h.id for h in store.search("休み")]
    assert ids == ["preference/weekend"]


def test_category_filter_applies_to_semantic_hits(store: MemoryStore) -> None:
    ids = [h.id for h in store.search("ランドリー", category="preference")]
    assert ids == []


def test_limits(tmp_path: Path, fake: FakeEmbedder) -> None:
    s = MemoryStore(tmp_path / "m", embedder=fake)
    for i in range(12):
        s.save(title=f"洗濯 {i}", category="knowledge", summary="s", memory_id=f"knowledge/k{i}")
    for i in range(8):
        s.save(title=f"ランドリー {i}", category="knowledge", summary="s",
               memory_id=f"knowledge/s{i}")
    hits = s.search("洗濯")
    assert len(hits) == store_module.SEARCH_LIMIT
    assert all(h.match == "キーワード" for h in hits)
    hits = s.search("週末 洗濯")  # キーワードでは当たらない（「週末」を含む記憶がない）
    semantic = [h for h in hits if h.match == "意味"]
    assert len(semantic) == store_module.SEMANTIC_LIMIT


def test_empty_query_returns_all_without_calling_embedder(
    store: MemoryStore, fake: FakeEmbedder
) -> None:
    fake.calls.clear()
    assert len(store.search("")) == 4
    assert fake.calls == []


def test_only_changed_memories_are_reembedded(store: MemoryStore, fake: FakeEmbedder) -> None:
    store.search("洗濯")
    fake.calls.clear()
    store.search("週末")
    assert fake.embedded_texts() == ["週末"]  # 記憶は作り直さず、問い合わせだけ
    store.save(title="冷蔵庫", category="possession", summary="型番 EF-9999",
               memory_id="possession/fridge")
    fake.calls.clear()
    store.search("週末")
    texts = fake.embedded_texts()
    assert len(texts) == 2 and texts[0] == "週末" and "EF-9999" in texts[1]


def test_deleted_memories_leave_the_cache(store: MemoryStore) -> None:
    store.search("洗濯")
    store.delete("possession/fridge")
    store.search("洗濯")
    data = json.loads((store.root / VECTORS_FILE).read_text(encoding="utf-8"))
    assert "possession/fridge" not in data["items"]


def test_body_is_not_embedded(tmp_path: Path, fake: FakeEmbedder) -> None:
    s = MemoryStore(tmp_path / "m", embedder=fake)
    s.save(title="メモ", category="knowledge", summary="s", body="洗濯のこと",
           memory_id="knowledge/memo")
    s.search("x")
    assert all("洗濯のこと" not in t for t in fake.embedded_texts())


def test_embedder_down_falls_back_to_keyword_with_note(
    store: MemoryStore, fake: FakeEmbedder
) -> None:
    fake.down = True
    result = store.search_detailed("洗濯")
    assert [h.id for h in result.hits] == ["possession/washer"]
    assert not result.semantic_used
    assert result.note is not None and "キーワード検索だけ" in result.note


def test_no_embedder_means_keyword_only_without_note(tmp_path: Path) -> None:
    s = MemoryStore(tmp_path / "m")
    s.save(title="洗濯機", category="possession", summary="s", memory_id="possession/w")
    result = s.search_detailed("ランドリー")
    assert result.hits == [] and not result.semantic_used and result.note is None


def test_broken_or_other_model_cache_is_rebuilt(store: MemoryStore, fake: FakeEmbedder) -> None:
    path = store.root / VECTORS_FILE
    for content in ["not json", json.dumps({"model": "other", "items": {}})]:
        path.write_text(content, encoding="utf-8")
        fake.calls.clear()
        assert store.search("ランドリー")[0].id == "possession/washer"
        assert len(fake.embedded_texts()) == 5  # 記憶 4 件＋問い合わせ
        assert json.loads(path.read_text(encoding="utf-8"))["model"] == "fake"


def test_vectors_file_is_not_in_memory_history(store: MemoryStore) -> None:
    store.search("洗濯")
    store.save(title="x", category="knowledge", summary="s", memory_id="knowledge/x")
    assert (store.root / VECTORS_FILE).exists()
    git = shutil.which("git")
    assert git is not None
    tracked = subprocess.run(  # noqa: S603  引数はテストで決めた固定の値
        [git, "-C", str(store.root), "ls-files"], capture_output=True, text=True, check=True
    ).stdout.split()
    assert VECTORS_FILE not in tracked


def test_cache_roundtrip() -> None:
    cache = VectorCache("m", {"a/b": ("h", [1.0, 2.0])})
    path_text = cache.to_json()
    data = json.loads(path_text)
    assert data == {"model": "m", "items": {"a/b": {"hash": "h", "vector": [1.0, 2.0]}}}


def test_cosine_edge_cases() -> None:
    assert cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine([0.0, 0.0], [1.0, 0.0]) == 0.0
    assert cosine([1.0], [1.0, 0.0]) == 0.0


@pytest.mark.parametrize(
    "url",
    ["http://example.com:11434", "https://127.0.0.1:11434", "http://192.168.1.2:11434",
     "http://127.0.0.1.example.com", "http://localhost:11434"],
)
def test_ollama_must_be_local(url: str) -> None:
    with pytest.raises(ValueError):
        OllamaEmbedder(base_url=url)


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434", "http://127.0.0.1:11434/"])
def test_ollama_local_urls_are_accepted(url: str) -> None:
    assert OllamaEmbedder(base_url=url).base_url.startswith("http://")


def test_ollama_unreachable_raises_unavailable() -> None:
    embedder = OllamaEmbedder(base_url="http://127.0.0.1:9", timeout=2)
    with pytest.raises(EmbedderUnavailable):
        embedder.embed(["x"])


@pytest.mark.ollama
def test_real_ollama_finds_related_memories(tmp_path: Path) -> None:
    s = MemoryStore(tmp_path / "m", embedder=OllamaEmbedder())
    s.save(title="ドラム洗濯機", category="possession", summary="ドラム式洗濯機はメーカー AB-1234",
           tags=["家電", "洗濯機"], memory_id="possession/washer")
    s.save(title="週末の過ごし方", category="preference",
           summary="週末はキャンプや散歩など外で過ごすのが好き", tags=["好み"],
           memory_id="preference/weekend")
    s.save(title="コーヒーの好み", category="preference",
           summary="浅煎りで酸味のあるコーヒーが好き", memory_id="preference/coffee")
    s.save(title="呼び名", category="profile", summary="「たろう」と呼ぶ", memory_id="profile/name")
    assert s.search("洗濯物")[0].id == "possession/washer"
    assert s.search("休みの日")[0].id == "preference/weekend"
    assert s.search("飲み物")[0].id == "preference/coffee"
    assert s.search("呼び方")[0].id == "profile/name"


# ---- サーバーの表示 ----
@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _search_text(memory_dir: Path, embedder: FakeEmbedder, query: str) -> str:
    from mcp import Client
    from mcp_types import CallToolResult, TextContent

    from ai_memory.server import build_server

    async with Client(build_server(memory_dir, embedder=embedder)) as client:
        for mid, title in [("possession/washer", "ドラム洗濯機"), ("possession/fridge", "冷蔵庫")]:
            await client.call_tool(
                "memory_save",
                {"title": title, "category": "possession", "summary": "s", "id": mid},
            )
        result = await client.call_tool("memory_search", {"query": query})
    assert isinstance(result, CallToolResult) and not result.is_error
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


@pytest.mark.anyio
async def test_server_search_shows_how_each_hit_matched(tmp_path: Path) -> None:
    text = await _search_text(tmp_path / "m", FakeEmbedder(), "洗濯")
    lines = text.splitlines()
    assert lines[0].startswith("- [possession/washer]") and lines[0].endswith("｜キーワード")
    assert lines[1].startswith("- [possession/fridge]") and "｜意味 0." in lines[1]


@pytest.mark.anyio
async def test_server_search_reports_fallback(tmp_path: Path) -> None:
    fake = FakeEmbedder()
    fake.down = True
    text = await _search_text(tmp_path / "m", fake, "洗濯")
    assert "possession/washer" in text
    assert "キーワード検索だけで答えた" in text
    assert "｜" not in text  # 意味で探していないときは、当たり方を添えない


def test_instructions_mention_semantic_search_and_rephrasing() -> None:
    from ai_memory.server import INSTRUCTIONS

    assert "意味の近い記憶" in INSTRUCTIONS
    assert "言い換え" in INSTRUCTIONS


def test_main_uses_local_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    from ai_memory import server as server_module

    seen: dict[str, object] = {}

    def fake_build(memory_dir: Path, embedder: object = None) -> object:
        seen["embedder"] = embedder

        class _S:
            def run(self, transport: str) -> None:
                seen["transport"] = transport

        return _S()

    monkeypatch.setattr(server_module, "build_server", fake_build)
    server_module.main()
    embedder = seen["embedder"]
    assert isinstance(embedder, OllamaEmbedder)
    assert embedder.base_url == "http://127.0.0.1:11434"
    assert seen["transport"] == "stdio"


def test_keyword_and_semantic_total_is_capped(tmp_path: Path, fake: FakeEmbedder) -> None:
    s = MemoryStore(tmp_path / "m", embedder=fake)
    for i in range(7):
        s.save(title=f"洗濯 {i}", category="knowledge", summary="s", memory_id=f"knowledge/k{i}")
    for i in range(5):
        s.save(title=f"ランドリー {i}", category="knowledge", summary="s",
               memory_id=f"knowledge/s{i}")
    hits = s.search("洗濯")
    assert len(hits) == store_module.SEARCH_LIMIT
    assert [h.match for h in hits] == ["キーワード"] * 7 + ["意味"] * 3


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


@pytest.mark.parametrize(
    "body",
    [b'{"embeddings": [[null, 1]]}', b'{"embeddings": [["a"]]}', b'{"embeddings": 3}',
     b"not json"],
)
def test_malformed_ollama_response_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    from ai_memory import vectors

    monkeypatch.setattr(vectors._OPENER, "open", lambda *a, **k: _FakeResponse(body))
    with pytest.raises(EmbedderUnavailable):
        OllamaEmbedder().embed(["x"])


def test_incomplete_read_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client

    from ai_memory import vectors

    def boom(*a: object, **k: object) -> object:
        raise http.client.IncompleteRead(b"")

    monkeypatch.setattr(vectors._OPENER, "open", boom)
    with pytest.raises(EmbedderUnavailable):
        OllamaEmbedder().embed(["x"])


_PROXY_PROBE = """
import sys
from ai_memory.vectors import EmbedderUnavailable, OllamaEmbedder
try:
    OllamaEmbedder(base_url="http://127.0.0.1:9", timeout=2).embed(["x"])
except EmbedderUnavailable:
    pass
"""


def test_proxy_settings_are_ignored() -> None:
    """起動時にプロキシが設定されていても、プロキシには接続しない（記憶を PC の外に出さない）。"""
    import os
    import socket
    import sys
    import threading

    proxy = socket.socket()
    proxy.bind(("127.0.0.1", 0))
    proxy.listen(1)
    proxy.settimeout(8)
    connected: list[bool] = []

    def accept() -> None:
        try:
            conn, _ = proxy.accept()
            connected.append(True)
            conn.close()
        except OSError:
            pass

    thread = threading.Thread(target=accept)
    thread.start()
    url = f"http://127.0.0.1:{proxy.getsockname()[1]}"
    env = {k: v for k, v in os.environ.items() if k.lower() != "no_proxy"}
    env.update(HTTP_PROXY=url, http_proxy=url)
    try:
        subprocess.run(  # noqa: S603  引数はテストで決めた固定の値
            [sys.executable, "-c", _PROXY_PROBE], env=env, check=True, timeout=30
        )
    finally:
        proxy.close()  # accept を待ち切らずに抜けさせる
        thread.join()
    assert connected == []


def test_instructions_examples_were_verified() -> None:
    from ai_memory.server import INSTRUCTIONS

    assert "「ランドリー」で洗濯機" not in INSTRUCTIONS


def test_search_survives_unwritable_vector_cache(store: MemoryStore) -> None:
    (store.root / VECTORS_FILE).mkdir()  # ファイルとして書けない状態にする
    result = store.search_detailed("ランドリー")
    assert result.semantic_used
    assert result.hits[0].id == "possession/washer"


def test_truncated_keyword_hits_are_reported(tmp_path: Path, fake: FakeEmbedder) -> None:
    for embedder in (None, fake):
        s = MemoryStore(tmp_path / f"m{embedder is None}", embedder=embedder)
        for i in range(13):
            s.save(title=f"洗濯 {i}", category="knowledge", summary="s",
                   memory_id=f"knowledge/k{i}")
        result = s.search_detailed("洗濯")
        assert len(result.hits) == store_module.SEARCH_LIMIT
        assert result.note is not None and "ほかに 3 件" in result.note
    fake.down = True
    result = s.search_detailed("洗濯")
    assert result.note is not None
    assert "キーワード検索だけ" in result.note and "ほかに 3 件" in result.note


def test_cache_with_other_dimension_is_reembedded(store: MemoryStore, fake: FakeEmbedder) -> None:
    store.search("洗濯")
    path = store.root / VECTORS_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    data["items"]["possession/washer"]["vector"] = [1.0, 0.0]  # 次元が違う
    path.write_text(json.dumps(data), encoding="utf-8")
    fake.calls.clear()
    assert store.search("ランドリー")[0].id == "possession/washer"
    assert len(fake.embedded_texts()) == 2  # 問い合わせ＋次元の違う 1 件
