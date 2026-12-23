"""見て直す画面のテスト（直す・消す・戻す）。"""

from __future__ import annotations

import http.client
import re
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote, urlencode

import pytest

from ai_memory.store import MemoryStore
from ai_memory.web import MemoryWebServer, make_server

TOKEN = "edit-token-456"  # noqa: S105  テスト用の合言葉
WASHER = "possession/washer"


@pytest.fixture
def server(tmp_path: Path) -> Iterator[MemoryWebServer]:
    srv = make_server(tmp_path / "memories", token=TOKEN)
    srv.store.save(title="洗濯機", category="possession", summary="型番 AB-1234", memory_id=WASHER,
                   body="最初の本文")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _origin(srv: MemoryWebServer) -> str:
    return f"http://127.0.0.1:{srv.server_address[1]}"


def _post(srv: MemoryWebServer, path: str, fields: dict[str, str], *, origin: str | None = "",
          token: str | None = TOKEN, content_type: str = "application/x-www-form-urlencoded",
          host: str | None = None) -> tuple[int, str, str]:
    port = srv.server_address[1]
    data = dict(fields)
    if token is not None:
        data["t"] = token
    body = urlencode(data).encode("utf-8")
    headers = {"Host": host or f"127.0.0.1:{port}", "Content-Type": content_type}
    if origin is not None:
        headers["Origin"] = origin or _origin(srv)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("POST", path, body=body, headers=headers)
    res = conn.getresponse()
    text = res.read().decode("utf-8")
    location = res.getheader("Location") or ""
    conn.close()
    return res.status, text, location


def _get(srv: MemoryWebServer, path: str) -> tuple[int, str]:
    port = srv.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
    res = conn.getresponse()
    text = res.read().decode("utf-8")
    conn.close()
    return res.status, text


def _base(srv: MemoryWebServer, memory_id: str = WASHER) -> str:
    """編集画面に入っている、開いたときの内容の印。"""
    _, body = _get(srv, f"/edit?t={TOKEN}&id={memory_id}")
    found = re.search(r'name="base" value="([0-9a-f]+)"', body)
    assert found is not None
    return found.group(1)


def _fields(**kw: str) -> dict[str, str]:
    base = {"id": WASHER, "category": "possession", "title": "洗濯機", "summary": "型番 AB-1234",
            "tags": "", "links": "", "body": "", "_editing": "1"}
    base.update(kw)
    return base


def test_edit_save_goes_through_store_and_history(server: MemoryWebServer) -> None:
    status, _, location = _post(server, "/save", _fields(base=_base(server), summary="型番 AB-9999",
                                                         tags="家電, 洗濯", body="新しい本文",
                                                         links="https://example.com/m.pdf"))
    assert status == 303 and location == f"/m?t={TOKEN}&id={quote(WASHER)}"
    mem = server.store.read(WASHER)
    assert (mem.summary, mem.tags, mem.body, mem.links) == (
        "型番 AB-9999", ["家電", "洗濯"], "新しい本文", ["https://example.com/m.pdf"])
    assert [e.version for e in server.store.history(WASHER)] == [2, 1]
    assert "AB-9999" in (server.store.root / "index.md").read_text(encoding="utf-8")


def test_new_memory_without_id(server: MemoryWebServer) -> None:
    status, _, location = _post(server, "/save", _fields(id="", _editing="", category="knowledge",
                                                         title="manual", summary="手順"))
    assert status == 303
    assert server.store.read("knowledge/manual").summary == "手順"
    assert "id=knowledge/manual" in location


@pytest.mark.parametrize("fields,message", [
    ({"body": "カード 4111 1111 1111 1111"}, "秘密情報"),
    ({"id": "possession/Bad", "_editing": ""}, "id"),
    ({"links": "Bad/Id"}, "分類"),
    ({"title": ""}, "タイトル"),
])
def test_save_errors_are_shown_and_nothing_changes(
    server: MemoryWebServer, fields: dict[str, str], message: str
) -> None:
    before = (server.store.root / "possession" / "washer.md").read_bytes()
    files = sorted(p.name for p in server.store.root.rglob("*.md"))
    status, body, _ = _post(server, "/save", _fields(base=_base(server), **fields))
    assert status == 400 and message in body
    note = re.search(r'<p class="note">(.*?)</p>', body)
    assert note is not None and "4111" not in note.group(1)  # エラーの文面には値を出さない
    assert (server.store.root / "possession" / "washer.md").read_bytes() == before
    assert sorted(p.name for p in server.store.root.rglob("*.md")) == files


def test_delete_and_restore(server: MemoryWebServer) -> None:
    _post(server, "/save", _fields(base=_base(server), body="2 番目の本文"))
    status, _, location = _post(server, "/restore", {"id": WASHER, "version": "1"})
    assert status == 303 and server.store.read(WASHER).body == "最初の本文"
    status, _, location = _post(server, "/delete", {"id": WASHER})
    assert status == 303 and location == f"/?t={TOKEN}"
    assert [m.id for m in server.store.list_all()] == []
    status, body, _ = _post(server, "/restore", {"id": WASHER, "version": "x"})
    assert status == 400 and "版の番号" in body


@pytest.mark.parametrize("kind", ["no-origin", "evil-origin", "no-token", "bad-token",
                                  "null-origin", "wrong-type", "bad-host"])
def test_changes_need_token_and_origin(server: MemoryWebServer, kind: str) -> None:
    before = (server.store.root / "possession" / "washer.md").read_bytes()
    port = server.server_address[1]
    options: dict[str, dict[str, object]] = {
        "no-origin": {"origin": None}, "evil-origin": {"origin": "http://evil.example.com"},
        "no-token": {"token": None}, "bad-token": {"token": "nope"},
        "null-origin": {"origin": "null"}, "wrong-type": {"content_type": "text/plain"},
        "bad-host": {"host": f"evil.example.com:{port}"},
    }
    kwargs = options[kind]
    for path, fields in [("/save", _fields(summary="乗っ取り")), ("/delete", {"id": WASHER}),
                         ("/restore", {"id": WASHER, "version": "1"})]:
        status, _, _ = _post(server, path, fields, **kwargs)  # type: ignore[arg-type]
        assert status == 403
    assert (server.store.root / "possession" / "washer.md").read_bytes() == before


@pytest.mark.parametrize("size", [1_100_000, 3_000_000, 10_000_000])
def test_oversized_form_is_rejected(server: MemoryWebServer, size: int) -> None:
    before = (server.store.root / "possession" / "washer.md").read_bytes()
    for _ in range(5):  # 接続がリセットされずに、毎回「大きすぎる」の画面が届く
        status, body, _ = _post(server, "/save", _fields(body="x" * size))
        assert status == 413 and "大きすぎます" in body
    assert (server.store.root / "possession" / "washer.md").read_bytes() == before


def test_edit_page_shows_current_values_escaped(server: MemoryWebServer) -> None:
    server.store.save(title="<b>x</b>", category="knowledge", summary="s", memory_id="knowledge/x",
                      body="</textarea><script>alert(1)</script>")
    status, body = _get(server, f"/edit?t={TOKEN}&id=knowledge/x")
    assert status == 200
    assert "<script>" not in body and "&lt;/textarea&gt;" in body
    assert 'name="t" value="edit-token-456"' in body
    status, body = _get(server, f"/edit?t={TOKEN}")
    assert status == 200 and '<select name="category">' in body


def test_detail_page_has_restore_and_delete_forms(server: MemoryWebServer) -> None:
    _post(server, "/save", _fields(base=_base(server), body="2"))
    status, body = _get(server, f"/m?t={TOKEN}&id={WASHER}")
    assert status == 200
    assert body.count('action="/restore"') == 2
    assert 'action="/delete"' in body
    assert re.search(r'<input type="hidden" name="t" value="edit-token-456">', body)


_MCP_SAVER = """
import sys
from ai_memory.store import MemoryStore
s = MemoryStore(sys.argv[1])
for i in range(int(sys.argv[2])):
    s.save(title=f"mcp {i}", category="knowledge", summary="s", memory_id=f"knowledge/mcp-{i}")
"""


@pytest.mark.slow
def test_web_and_other_process_save_at_the_same_time(server: MemoryWebServer) -> None:
    n = 40
    proc = subprocess.Popen(  # noqa: S603  引数はテストで決めた固定の値
        [sys.executable, "-c", _MCP_SAVER, str(server.store.root), str(n)],
        stderr=subprocess.PIPE, text=True,
    )
    statuses = []
    for i in range(n):
        status, _, _ = _post(server, "/save", _fields(id=f"knowledge/web-{i}", _editing="",
                                                      category="knowledge", title=f"web {i}"))
        statuses.append(status)
    _, err = proc.communicate(timeout=600)
    assert proc.returncode == 0, err
    assert statuses == [303] * n
    ids = {m.id for m in MemoryStore(server.store.root).list_all()}
    for i in range(n):
        assert f"knowledge/web-{i}" in ids and f"knowledge/mcp-{i}" in ids
    index = (server.store.root / "index.md").read_text(encoding="utf-8")
    assert index.count("[knowledge/") == 2 * n


def test_new_form_does_not_overwrite_existing(server: MemoryWebServer) -> None:
    before = (server.store.root / "possession" / "washer.md").read_bytes()
    status, body, _ = _post(server, "/save", _fields(_editing="", summary="上書き"))
    assert status == 400 and "もうあります" in body
    assert (server.store.root / "possession" / "washer.md").read_bytes() == before


def test_edit_refuses_when_changed_elsewhere(server: MemoryWebServer) -> None:
    base = _base(server)
    server.store.save(title="洗濯機", category="possession", summary="AI が直した",
                      memory_id=WASHER)  # 画面を開いた後に、AI などがほかで書き換えた
    status, body, _ = _post(server, "/save", _fields(base=base, summary="画面から"))
    assert status == 400 and "ほかで書き換えられました" in body
    assert server.store.read(WASHER).summary == "AI が直した"
    status, _, _ = _post(server, "/save", _fields(base=_base(server), summary="画面から"))
    assert status == 303 and server.store.read(WASHER).summary == "画面から"


def test_unexpected_error_gives_500_page(
    server: MemoryWebServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(server.store, "delete", broken)
    monkeypatch.setattr(server.store, "scan", broken)
    status, body, _ = _post(server, "/delete", {"id": WASHER})
    assert status == 500 and "思わぬエラー" in body and "disk full" not in body
    status, body = _get(server, f"/?t={TOKEN}")
    assert status == 500 and "思わぬエラー" in body


def test_new_form_does_not_overwrite_unreadable_file(server: MemoryWebServer) -> None:
    broken = server.store.root / "knowledge" / "hand.md"
    broken.parent.mkdir(exist_ok=True)
    broken.write_text("手で書いた、形式の壊れたメモ", encoding="utf-8")
    status, body, _ = _post(server, "/save", _fields(id="knowledge/hand", _editing="",
                                                     category="knowledge", title="新しい"))
    assert status == 400 and "もうあります" in body
    assert broken.read_text(encoding="utf-8") == "手で書いた、形式の壊れたメモ"


def test_body_with_leading_newline_survives_edit_roundtrip(server: MemoryWebServer) -> None:
    import html as html_mod

    server.store.save(title="t", category="knowledge", summary="s", memory_id="knowledge/nl",
                      body="\n\nindented", links=["possession/washer"])
    _, page = _get(server, f"/edit?t={TOKEN}&id=knowledge/nl")
    # ブラウザと同じく、textarea の開始タグ直後の改行 1 つを捨てて値を取り出す
    fields = {}
    for name in ("body", "links"):
        found = re.search(rf'<textarea name="{name}"[^>]*>(.*?)</textarea>', page, re.S)
        assert found is not None
        value = html_mod.unescape(found.group(1))
        fields[name] = value[1:] if value.startswith("\n") else value
    status, _, _ = _post(server, "/save", _fields(
        id="knowledge/nl", category="knowledge", title="t", summary="s",
        base=_base(server, "knowledge/nl"), **fields))
    assert status == 303
    mem = server.store.read("knowledge/nl")
    assert mem.body == "\n\nindented" and mem.links == ["possession/washer"]


def test_edit_page_warns_about_tags_with_separators(server: MemoryWebServer) -> None:
    server.store.save(title="t", category="knowledge", summary="s", memory_id="knowledge/tg",
                      tags=["白、黒"])
    _, page = _get(server, f"/edit?t={TOKEN}&id=knowledge/tg")
    assert "2 つのタグに分かれます" in page
    _, page = _get(server, f"/edit?t={TOKEN}&id={WASHER}")
    assert "2 つのタグに分かれます" not in page


@pytest.mark.parametrize("name", ["Hand.md", "HAND.md", "Hand.MD", "hand.MD", "Hand.Md"])
def test_new_form_does_not_overwrite_file_differing_in_case(
    server: MemoryWebServer, name: str
) -> None:
    hand = server.store.root / "knowledge" / name
    hand.parent.mkdir(exist_ok=True)
    hand.write_text("手書きの大事なメモ", encoding="utf-8")
    status, body, _ = _post(server, "/save", _fields(id="knowledge/hand", _editing="",
                                                     category="knowledge", title="新しい"))
    assert status == 400 and "もうあります" in body
    assert hand.read_text(encoding="utf-8") == "手書きの大事なメモ"


def test_handler_has_read_timeout() -> None:
    from ai_memory.web import _Handler

    assert _Handler.timeout is not None and 0 < _Handler.timeout <= 60
