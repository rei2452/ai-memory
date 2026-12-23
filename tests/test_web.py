"""見て直す画面のテスト（見る・探す）。"""

from __future__ import annotations

import http.client
import threading
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import pytest

from ai_memory.store import MemoryStore
from ai_memory.web import SECURITY_HEADERS, MemoryWebServer, make_server

TOKEN = "test-token-123"  # noqa: S105  テスト用の合言葉


@pytest.fixture
def server(tmp_path: Path) -> Iterator[MemoryWebServer]:
    srv = make_server(tmp_path / "memories", token=TOKEN)
    store = srv.store
    store.save(title="洗濯機", category="possession", summary="型番 AB-1234", tags=["家電"],
               memory_id="possession/washer", body="槽洗浄は月 1 回")
    store.save(title="説明書", category="knowledge", summary="手入れの手順",
               memory_id="knowledge/manual",
               links=["possession/washer", "https://example.com/m.pdf", "possession/none"])
    store.save(title="<script>alert(1)</script>", category="knowledge",
               summary="<img src=x onerror=alert(2)>", memory_id="knowledge/xss",
               body="</pre><script>alert(3)</script>", tags=["<b>t</b>"])
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _get(
    srv: MemoryWebServer, path: str, host: str | None = None
) -> tuple[int, str, dict[str, str]]:
    port = srv.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{port}"}
    conn.request("GET", path, headers=headers)
    res = conn.getresponse()
    body = res.read().decode("utf-8")
    conn.close()
    return res.status, body, {k: v for k, v in res.getheaders()}


def test_listens_only_on_loopback(server: MemoryWebServer, tmp_path: Path) -> None:
    assert server.server_address[0] == "127.0.0.1"
    for host in ("0.0.0.0", "", "::", "192.168.0.10", "localhost"):  # noqa: S104  断るか確かめる
        with pytest.raises(ValueError):
            make_server(tmp_path / "m2", host=host)


@pytest.mark.parametrize("path", ["/", "/?t=wrong", "/?t=", "/m?id=possession/washer",
                                  "/m?t=test-token-12&id=possession/washer"])
def test_requests_without_valid_token_are_rejected(server: MemoryWebServer, path: str) -> None:
    status, body, _ = _get(server, path)
    assert status == 403
    assert "洗濯機" not in body


def test_foreign_host_header_is_rejected(server: MemoryWebServer) -> None:
    status, _, _ = _get(server, f"/?t={TOKEN}", host="evil.example.com")
    assert status == 403


def test_index_lists_same_memories_as_store(server: MemoryWebServer) -> None:
    status, body, headers = _get(server, f"/?t={TOKEN}")
    assert status == 200
    for mem in server.store.list_all():
        assert f"id={quote(mem.id)}" in body
    assert "持ち物" in body and "知識・手順" in body
    for name, value in SECURITY_HEADERS.items():
        assert headers[name] == value


def test_search_matches_store(server: MemoryWebServer) -> None:
    status, body, _ = _get(server, f"/?t={TOKEN}&q={quote('型番')}")
    assert status == 200
    expected = [h.id for h in server.store.search("型番")]
    assert expected == ["possession/washer"]
    assert "id=possession/washer" in body
    assert "id=knowledge/manual" not in body


def test_detail_shows_body_links_backlinks_and_history(server: MemoryWebServer) -> None:
    status, body, _ = _get(server, f"/m?t={TOKEN}&id=possession/washer")
    assert status == 200
    assert "槽洗浄は月 1 回" in body
    assert "この記憶につながっている記憶" in body and "説明書" in body
    assert "版 1" in body and "保存" in body
    status, body, _ = _get(server, f"/m?t={TOKEN}&id=knowledge/manual")
    assert 'href="https://example.com/m.pdf" rel="noreferrer noopener"' in body
    assert "possession/none" in body and "見つからない" in body


def test_html_in_memories_is_shown_as_text(server: MemoryWebServer) -> None:
    for path in (f"/?t={TOKEN}", f"/m?t={TOKEN}&id=knowledge/xss",
                 f"/?t={TOKEN}&q={quote('<script>')}"):
        status, body, _ = _get(server, path)
        assert status == 200
        assert "<script>" not in body
        assert "<img" not in body and "<b>t</b>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body


def test_unknown_or_invalid_ids_are_errors_not_crashes(server: MemoryWebServer) -> None:
    status, body, _ = _get(server, f"/m?t={TOKEN}&id=possession/none")
    assert status == 400
    status, _, _ = _get(server, f"/m?t={TOKEN}&id=../../etc")
    assert status == 400
    status, _, _ = _get(server, f"/nothing?t={TOKEN}")
    assert status == 404


def test_url_contains_token(tmp_path: Path) -> None:
    srv = make_server(tmp_path / "m")
    try:
        assert srv.url.startswith("http://127.0.0.1:")
        assert f"t={srv.token}" in srv.url and len(srv.token) >= 24
        other = make_server(tmp_path / "m")
        assert other.token != srv.token  # 起動のたびに作り直す
        other.server_close()
    finally:
        srv.server_close()


def test_web_uses_only_store_inside_package() -> None:
    import re

    import ai_memory.web as web

    source = Path(web.__file__).read_text(encoding="utf-8")
    imports = set(re.findall(r"^\s*from (ai_memory\.\w+) import", source, re.MULTILINE))
    assert imports <= {"ai_memory.store", "ai_memory.server"}
    assert re.findall(r"from ai_memory\.server import (\w+)", source) == ["memory_dir_from_env"]


def test_store_unchanged_by_viewing(server: MemoryWebServer) -> None:
    before = [(m.id, m.updated) for m in server.store.list_all()]
    _get(server, f"/?t={TOKEN}")
    _get(server, f"/m?t={TOKEN}&id=possession/washer")
    after = [(m.id, m.updated) for m in MemoryStore(server.store.root).list_all()]
    assert before == after


# ---- store と同じ結果か ----
class _FakeEmbedder:
    model = "fake"

    def __init__(self) -> None:
        self.down = False

    def embed(self, texts: list[str]) -> list[list[float]]:
        from ai_memory.vectors import EmbedderUnavailable

        if self.down:
            raise EmbedderUnavailable("Ollama に接続できなかった")
        return [[1.0, 0.0] if ("洗濯" in x or "ランドリー" in x) else [0.0, 1.0] for x in texts]


def _ids_in_results(body: str) -> list[str]:
    import re
    from urllib.parse import unquote

    section = body.split("の結果</h2>", 1)[1]
    return [unquote(m) for m in re.findall(r'href="/m\?t=[^&"]+&amp;id=([^"&]+)"', section)]


@pytest.fixture
def rich(tmp_path: Path) -> Iterator[tuple[MemoryWebServer, _FakeEmbedder]]:
    fake = _FakeEmbedder()
    srv = make_server(tmp_path / "rich", embedder=fake, token=TOKEN)
    for i in range(12):
        srv.store.save(title=f"洗濯 {i:02d}", category="knowledge", summary="s",
                       memory_id=f"knowledge/k{i:02d}")
    srv.store.save(title="ランドリー", category="possession", summary="s",
                   memory_id="possession/laundry")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv, fake
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize("q", ["洗濯", "ランドリー", "なし"])
def test_search_page_matches_store_order_and_notes(
    rich: tuple[MemoryWebServer, _FakeEmbedder], q: str
) -> None:
    srv, fake = rich
    for down in (False, True):
        fake.down = down
        result = srv.store.search_detailed(q)
        status, body, _ = _get(srv, f"/?t={TOKEN}&q={quote(q)}")
        assert status == 200
        assert _ids_in_results(body) == [h.id for h in result.hits]
        for h in result.hits:
            if h.score is not None:
                assert f"（意味 {h.score:.2f}）" in body
        if result.note:
            assert html_escape(result.note) in body


def html_escape(text: str) -> str:
    import html

    return html.escape(text, quote=True)


def test_detail_matches_store(server: MemoryWebServer) -> None:
    server.store.save(title="洗濯機", category="possession", summary="型番 AB-9999",
                      memory_id="possession/washer")
    status, body, _ = _get(server, f"/m?t={TOKEN}&id=possession/washer")
    mem = server.store.read("possession/washer")
    for value in (mem.title, mem.summary, mem.created, mem.updated, *mem.tags):
        assert html_escape(value) in body
    assert body.count("<tr><td>版 ") == len(server.store.history("possession/washer")) == 2


def test_history_failure_is_shown_not_crashed(
    server: MemoryWebServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ai_memory.store import MemoryStoreError

    def broken(memory_id: str) -> object:
        raise MemoryStoreError("履歴を使えません: git がない")

    monkeypatch.setattr(server.store, "history", broken)
    status, body, _ = _get(server, f"/m?t={TOKEN}&id=possession/washer")
    assert status == 200 and "履歴を使えません: git がない" in body


def test_unreadable_files_are_listed(server: MemoryWebServer) -> None:
    (server.store.root / "knowledge" / "broken.md").write_text("no front matter", encoding="utf-8")
    status, body, _ = _get(server, f"/?t={TOKEN}")
    assert status == 200 and "読めなかったファイル" in body and "broken.md" in body


@pytest.mark.parametrize("args", [["x"], ["99999999"]])
def test_main_reports_bad_port_in_one_line(
    args: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sys

    from ai_memory import web

    monkeypatch.setenv("AI_MEMORY_DIR", str(tmp_path / "m"))
    monkeypatch.setattr(sys, "argv", ["ai_memory.web", *args])
    with pytest.raises(SystemExit) as info:
        web.main()
    assert isinstance(info.value.code, str) and "番号" in info.value.code


def test_tags_do_not_use_the_file_color() -> None:
    import re

    from ai_memory.web import CSS

    rules = dict(re.findall(r"([.\w-]+)\{([^}]*)\}", CSS.replace("\n", "")))
    assert "#1a7f37" not in rules[".tag"]
    assert "#1a7f37" in rules[".path"]


def test_main_reports_unusable_memory_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import sys

    from ai_memory import web

    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("AI_MEMORY_DIR", str(blocker / "m"))  # ファイルの下には作れない
    monkeypatch.setattr(sys, "argv", ["ai_memory.web"])
    with pytest.raises(SystemExit) as info:
        web.main()
    assert isinstance(info.value.code, str)
    assert "記憶フォルダ" in info.value.code and "番号" not in info.value.code
