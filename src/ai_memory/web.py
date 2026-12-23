"""記憶を見て確かめるブラウザ用のページ（標準ライブラリだけで作る）。

`python -m ai_memory.web` で 127.0.0.1 だけで待ち受け、起動のたびに作る合言葉（トークン）を
付けた URL を表示する。合言葉のないリクエストは断る。ai_memory の中では store だけを使う。
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import secrets
import sys
import traceback
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from ai_memory.store import (
    CATEGORIES,
    CATEGORY_LABELS,
    Embedder,
    Memory,
    MemoryStore,
    MemoryStoreError,
    OllamaEmbedder,
)

HOST = "127.0.0.1"
# 画面から送れる内容の上限（記憶 1 件には十分な大きさ）
MAX_FORM_BYTES = 1_000_000
# 大きすぎる送信でも、ここまでは読み捨ててから断る。読まずに接続を閉じると、Windows は
# 接続をリセットし、送り手に「大きすぎる」の画面が届かない。これを超える送信は読み捨てを
# 途中でやめるので、画面が届かないことがある（記憶 1 件でここまで大きくなることはない）
MAX_DRAIN_BYTES = 32_000_000
DEFAULT_PORT = 8765

# ページの外の資源を一切読み込ませない。記憶の中に HTML があっても動かないようにする
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    # 合言葉は URL に入っているので、外のサイトへのリンクを開いても送り元を渡さない。
    # no-referrer にすると、ブラウザは自分のページからのフォームの送信でも Origin を
    # null にしてしまい、変更の操作を受け付けられなくなる（実際のブラウザで確かめた）
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}

CSS = """
body{margin:0;background:#f6f8fa;color:#1f2328;font-family:"Yu Gothic UI",Meiryo,sans-serif;
line-height:1.7}
main{max-width:880px;margin:0 auto;padding:24px 16px}
section{background:#fff;border:1px solid #d0d7de;border-radius:8px;padding:16px 20px;
margin-bottom:16px}
h1{font-size:1.4em;margin:0 0 12px}h2{font-size:1.1em;margin:0 0 8px}
a{color:#0969da;text-decoration:none}a:hover{text-decoration:underline}
.muted{color:#59636e}.tag{display:inline-block;font-size:.8em;color:#59636e;
border:1px solid #d0d7de;border-radius:4px;padding:0 6px;margin-right:4px}
.path{color:#1a7f37}
.note{color:#9a6700}ul{padding-left:1.2em;margin:4px 0}
pre{white-space:pre-wrap;word-break:break-word;background:#f6f8fa;padding:12px;border-radius:6px}
form{display:flex;gap:8px}input[type=search]{flex:1;font:inherit;padding:6px 8px;
border:1px solid #d0d7de;border-radius:6px}
button{font:inherit;padding:6px 14px;border:1px solid #0969da;background:#0969da;color:#fff;
border-radius:6px}button.sub{padding:2px 10px;background:#fff;color:#0969da}
button.danger{background:#fff;color:#9a6700;border-color:#9a6700}form.inline{display:inline}
form.edit{flex-direction:column}label{display:flex;flex-direction:column;gap:4px;
color:#59636e}input,select,textarea{font:inherit;color:#1f2328;padding:6px 8px;
border:1px solid #d0d7de;border-radius:6px}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #d0d7de;padding:4px 8px;
text-align:left}
@media (max-width:600px){main{padding:12px 8px}section{padding:12px}}
"""


def _e(text: object) -> str:
    return html.escape(str(text), quote=True)


class _Handler(BaseHTTPRequestHandler):

    # 送ると言った量より少なく送ってくる相手で、処理の流れが止まり続けないようにする
    timeout = 30
    server: MemoryWebServer

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """アクセスの記録は出さない（URL に合言葉が入るため）。"""

    # ---- 共通 ----
    def _send(self, status: int, body: str) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _page(self, title: str, content: str, status: int = 200) -> None:
        self._send(status, (
            "<!DOCTYPE html><html lang=\"ja\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{_e(title)}</title><style>{CSS}</style></head><body><main>"
            f"{content}</main></body></html>"
        ))

    def _host_ok(self) -> bool:
        """Host が自分の PC の名前か（別の名前を 127.0.0.1 に向ける攻撃を断る）。"""
        host = (self.headers.get("Host") or "").strip()
        port = self.server.server_address[1]
        return host in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _token_ok(self, query: dict[str, list[str]]) -> bool:
        given = query.get("t", [""])[0]
        return hmac.compare_digest(given.encode("utf-8"), self.server.token.encode("utf-8"))

    def _link(self, path: str, **params: str) -> str:
        parts = [f"t={quote(self.server.token)}"]
        parts += [f"{k}={quote(v)}" for k, v in params.items()]
        return f"{path}?{'&'.join(parts)}"

    # ---- 受付 ----
    def do_GET(self) -> None:  # noqa: N802  http.server の決まった名前
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if not self._host_ok() or not self._token_ok(query):
            self._page("拒否", "<section><h1>このページは開けません</h1>"
                       "<p>起動したときに表示された URL（合言葉付き）から開いてください。</p>"
                       "</section>", status=403)
            return
        routes: dict[str, Callable[[dict[str, list[str]]], None]] = {
            "/": self._index, "/m": self._detail, "/edit": self._edit,
        }
        handler = routes.get(url.path)
        if handler is None:
            self._page("見つかりません", "<section><h1>ページが見つかりません</h1></section>", 404)
            return
        try:
            handler(query)
        except MemoryStoreError as e:
            self._page("エラー", f"<section><h1>開けませんでした</h1><p class=\"note\">{_e(e)}"
                       f"</p><p><a href=\"{_e(self._link('/'))}\">一覧へ</a></p></section>", 400)
        except Exception:  # noqa: BLE001  思わぬ失敗でも、理由の分かる画面を返して止まらない
            self._unexpected()

    # ---- ページ ----
    def _search_form(self, q: str = "") -> str:
        return (
            "<form method=\"get\" action=\"/\">"
            f"<input type=\"hidden\" name=\"t\" value=\"{_e(self.server.token)}\">"
            f"<input type=\"search\" name=\"q\" value=\"{_e(q)}\" placeholder=\"記憶を探す\">"
            "<button type=\"submit\">探す</button></form>"
        )

    def _item(self, memory_id: str, title: str, summary: str, tags: list[str],
              extra: str = "") -> str:
        tag_html = "".join(f"<span class=\"tag\">{_e(t)}</span>" for t in tags)
        return (
            f"<li><a href=\"{_e(self._link('/m', id=memory_id))}\">{_e(title)}</a>"
            f"<span class=\"muted\">：{_e(summary)}</span> {tag_html}{extra}</li>"
        )

    def _index(self, query: dict[str, list[str]]) -> None:
        store = self.server.store
        q = query.get("q", [""])[0].strip()
        parts = [f"<section><h1>記憶</h1>{self._search_form(q)}"
                 f"<p><a href=\"{_e(self._link('/edit'))}\">＋ 新しい記憶</a></p></section>"]
        if q:
            result = store.search_detailed(q)
            items = [
                self._item(h.id, h.title, h.summary, h.tags,
                           f" <span class=\"muted\">（{_e(h.match)}"
                           + (f" {h.score:.2f}" if h.score is not None else "") + "）</span>")
                for h in result.hits
            ]
            body = f"<ul>{''.join(items)}</ul>" if items else "<p>当たる記憶はありません。</p>"
            note = f"<p class=\"note\">{_e(result.note)}</p>" if result.note else ""
            parts.append(f"<section><h2>「{_e(q)}」の結果</h2>{body}{note}</section>")
        else:
            memories, skipped = store.scan()
            for category in CATEGORIES:
                items = [self._item(m.id, m.title, m.summary, m.tags)
                         for m in memories if m.category == category]
                if items:
                    parts.append(f"<section><h2>{_e(CATEGORY_LABELS[category])}"
                                 f"<span class=\"muted\">（{_e(category)}）</span></h2>"
                                 f"<ul>{''.join(items)}</ul></section>")
            if not memories:
                parts.append("<section><p>まだ記憶はありません。</p></section>")
            if skipped:
                items = [f"<li><span class=\"path\">{_e(rel)}</span>：{_e(reason)}</li>"
                         for rel, reason in skipped]
                parts.append("<section><h2 class=\"note\">読めなかったファイル</h2>"
                             f"<ul>{''.join(items)}</ul></section>")
        self._page("記憶", "".join(parts))

    def _detail(self, query: dict[str, list[str]]) -> None:
        store = self.server.store
        memory_id = query.get("id", [""])[0]
        mem = store.read(memory_id)
        links = store.links(memory_id)
        tags = "".join(f"<span class=\"tag\">{_e(t)}</span>" for t in mem.tags)
        parts = [
            f"<p><a href=\"{_e(self._link('/'))}\">← 一覧へ</a></p>",
            f"<section><h1>{_e(mem.title)}</h1><p>{_e(mem.summary)}</p><p>{tags}</p>"
            f"<p class=\"muted\"><span class=\"path\">{_e(mem.id)}</span>"
            f"・作成 {_e(mem.created)}・更新 {_e(mem.updated)}</p>"
            + (f"<pre>{_e(mem.body)}</pre>" if mem.body else "") + "</section>",
        ]
        if links.outgoing:
            items = []
            for link in links.outgoing:
                if link.is_url:
                    items.append(f"<li><a href=\"{_e(link.target)}\" rel=\"noreferrer noopener\""
                                 f" target=\"_blank\">{_e(link.target)}</a></li>")
                elif link.title is None:
                    items.append(f"<li>{_e(link.target)} <span class=\"note\">（見つからない）"
                                 "</span></li>")
                else:
                    items.append(f"<li><a href=\"{_e(self._link('/m', id=link.target))}\">"
                                 f"{_e(link.title)}</a></li>")
            parts.append(f"<section><h2>つながり</h2><ul>{''.join(items)}</ul></section>")
        if links.backlinks:
            items = [f"<li><a href=\"{_e(self._link('/m', id=key))}\">{_e(title)}</a></li>"
                     for key, title in links.backlinks]
            parts.append("<section><h2>この記憶につながっている記憶</h2>"
                         f"<ul>{''.join(items)}</ul></section>")
        try:
            entries = store.history(memory_id)
            rows = "".join(
                f"<tr><td>版 {e.version}</td><td>{_e(e.date)}</td><td>{_e(e.operation)}</td>"
                f"<td>{self._restore_button(memory_id, e.version) if e.exists else ''}</td></tr>"
                for e in entries
            )
            history = (f"<table><tr><th>版</th><th>日時</th><th>操作</th><th></th></tr>{rows}"
                       "</table>")
        except MemoryStoreError as e:
            history = f"<p class=\"muted\">{_e(e)}</p>"
        parts.append(f"<section><h2>履歴</h2>{history}</section>")
        parts.append(
            "<section><h2>直す・消す</h2><p>"
            f"<a href=\"{_e(self._link('/edit', id=memory_id))}\">この記憶を直す</a></p>"
            f"<form method=\"post\" action=\"/delete\">{self._hidden(id=memory_id)}"
            "<button type=\"submit\" class=\"danger\">アーカイブへ移す（AI に頼むと履歴から戻せる）"
            "</button></form></section>"
        )
        self._page(mem.title, "".join(parts))

    def _hidden(self, **fields: str) -> str:
        """POST のフォームに入れる合言葉と値。"""
        items = {"t": self.server.token, **fields}
        return "".join(f"<input type=\"hidden\" name=\"{_e(k)}\" value=\"{_e(v)}\">"
                       for k, v in items.items())

    def _restore_button(self, memory_id: str, version: int) -> str:
        return (f"<form method=\"post\" action=\"/restore\" class=\"inline\">"
                f"{self._hidden(id=memory_id, version=str(version))}"
                "<button type=\"submit\" class=\"sub\">この版に戻す</button></form>")

    def _edit(self, query: dict[str, list[str]], values: dict[str, str] | None = None,
              error: str | None = None) -> None:
        """記憶を直す（id があるとき）か、新しく作るページ。"""
        memory_id = query.get("id", [""])[0]
        if values is None:
            values = {"id": memory_id, "category": "knowledge", "title": "", "summary": "",
                      "tags": "", "links": "", "body": ""}
            if memory_id:
                mem = self.server.store.read(memory_id)
                values = {"id": mem.id, "category": mem.category, "title": mem.title,
                          "summary": mem.summary, "tags": ", ".join(mem.tags),
                          "links": "\n".join(mem.links), "body": mem.body,
                          "base": _fingerprint(mem)}
        editing = bool(values.get("id")) and bool(memory_id)
        options = "".join(
            f"<option value=\"{_e(c)}\"{' selected' if c == values['category'] else ''}>"
            f"{_e(CATEGORY_LABELS[c])}（{_e(c)}）</option>" for c in CATEGORIES
        )
        id_field = (
            f"{self._hidden(id=values['id'], _editing='1', base=values.get('base', ''))}"
            "<p class=\"muted\"><span class=\"path\">"
            f"{_e(values['id'])}</span></p>"
            f"<input type=\"hidden\" name=\"category\" value=\"{_e(values['category'])}\">"
            if editing else
            f"{self._hidden()}<label>分類<select name=\"category\">{options}</select></label>"
            "<label>id（分類/英小文字・数字・ハイフン。省くとタイトルから作る）"
            f"<input name=\"id\" value=\"{_e(values['id'])}\"></label>"
        )
        note = f"<p class=\"note\">{_e(error)}</p>" if error else ""
        if any(ch in t for t in values["tags"].split(", ") for ch in ",、") and not error:
            note += ("<p class=\"note\">カンマか「、」を含むタグがあります。この画面で保存すると、"
                     "そこで 2 つのタグに分かれます。</p>")
        back = self._link("/m", id=memory_id) if editing else self._link("/")
        self._page("記憶を直す" if editing else "新しい記憶", (
            f"<p><a href=\"{_e(back)}\">← 戻る</a></p>"
            f"<section><h1>{'記憶を直す' if editing else '新しい記憶'}</h1>{note}"
            "<form method=\"post\" action=\"/save\" class=\"edit\">"
            f"{id_field}"
            f"<label>タイトル<input name=\"title\" value=\"{_e(values['title'])}\"></label>"
            f"<label>概要（1 行）<input name=\"summary\" value=\"{_e(values['summary'])}\">"
            "</label>"
            f"<label>タグ（カンマ区切り）<input name=\"tags\" value=\"{_e(values['tags'])}\">"
            "</label>"
            "<label>つながり（記憶の id か URL を 1 行に 1 つ）"
            f"<textarea name=\"links\" rows=\"3\">\n{_e(values['links'])}</textarea></label>"
            f"<label>本文<textarea name=\"body\" rows=\"10\">\n{_e(values['body'])}</textarea>"
            "</label><button type=\"submit\">保存する</button></form></section>"
        ), status=400 if error else 200)

    # ---- 変更の操作（POST） ----
    def _origin_ok(self) -> bool:
        """送り元（Origin）が、このページ自身か。ほかのサイトからの書き換えを断る。"""
        port = self.server.server_address[1]
        origin = (self.headers.get("Origin") or "").strip()
        return origin in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    def do_POST(self) -> None:  # noqa: N802  http.server の決まった名前
        url = urlsplit(self.path)
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_FORM_BYTES:
            remaining = min(max(length, 0), MAX_DRAIN_BYTES)
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 65536))
                if not chunk:
                    break
                remaining -= len(chunk)
            self.close_connection = True
            self._page("拒否", "<section><h1>送られた内容が大きすぎます</h1>"
                       "<p>1 件の記憶は 1MB までにしてください。</p></section>", 413)
            return
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        form = parse_qs(raw, keep_blank_values=True)
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip()
        if (not self._host_ok() or not self._origin_ok() or not self._token_ok(form)
                or content_type != "application/x-www-form-urlencoded"):
            self._page("拒否", "<section><h1>この操作は受け付けられません</h1>"
                       "<p>このページの画面から操作してください。</p></section>", status=403)
            return
        routes: dict[str, Callable[[dict[str, str]], None]] = {
            "/save": self._save, "/delete": self._delete, "/restore": self._restore,
        }
        handler = routes.get(url.path)
        if handler is None:
            self._page("見つかりません", "<section><h1>ページが見つかりません</h1></section>", 404)
            return
        values = {k: v[0] for k, v in form.items()}
        try:
            handler(values)
        except MemoryStoreError as e:
            if url.path == "/save":
                query = {"id": [values.get("id", "")]} if values.get("_editing") else {}
                self._edit(query, values=_form_values(values), error=str(e))
                return
            self._page("エラー", f"<section><h1>できませんでした</h1><p class=\"note\">"
                       f"{_e(e)}</p><p><a href=\"{_e(self._link('/'))}\">一覧へ</a></p>"
                       "</section>", 400)
        except Exception:  # noqa: BLE001  思わぬ失敗でも、理由の分かる画面を返して止まらない
            self._unexpected()

    def _unexpected(self) -> None:
        """思わぬ失敗。中身（値）は画面に出さず、起動した画面に記録を残す。"""
        traceback.print_exc(file=sys.stderr)
        self._page("エラー", "<section><h1>思わぬエラーが起きました</h1><p class=\"note\">"
                   "記憶は変わっていないか、途中までしか変わっていない可能性があります。"
                   "起動した画面のエラー表示と、履歴を確かめてください。</p>"
                   f"<p><a href=\"{_e(self._link('/'))}\">一覧へ</a></p></section>", 500)

    def _redirect(self, location: str) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.end_headers()

    def _save(self, values: dict[str, str]) -> None:
        store = self.server.store
        memory_id = values.get("id", "").strip() or None
        if values.get("_editing"):
            # 画面を開いた後に AI などが書き換えていたら、その変更を黙って消さない
            current = store.read(values.get("id", ""))
            if not hmac.compare_digest(values.get("base", ""), _fingerprint(current)):
                raise MemoryStoreError(
                    "この画面を開いた後に、記憶がほかで書き換えられました。"
                    "いったん記憶のページに戻り、今の内容を見てから直してください。")
        elif memory_id is not None and (
            memory_id.casefold() in _existing_ids(store)
            # 念のため、保存先のファイルそのものがあるかも見る（Windows は .MD なども同じ扱い）
            or (store.root / f"{memory_id}.md").exists()
        ):
            raise MemoryStoreError(
                f"id「{memory_id}」の記憶はもうあります。直すときは、その記憶のページの"
                "「この記憶を直す」から開いてください。")
        tags = [t.strip() for t in values.get("tags", "").replace("、", ",").split(",")]
        links = [x.strip() for x in values.get("links", "").splitlines()]
        mem = store.save(
            title=values.get("title", ""), category=values.get("category", ""),
            summary=values.get("summary", ""), body=values.get("body", ""),
            tags=[t for t in tags if t], memory_id=memory_id, links=[x for x in links if x],
        )
        self._redirect(self._link("/m", id=mem.id))

    def _delete(self, values: dict[str, str]) -> None:
        self.server.store.delete(values.get("id", ""))
        self._redirect(self._link("/"))

    def _restore(self, values: dict[str, str]) -> None:
        try:
            version = int(values.get("version", ""))
        except ValueError as e:
            raise MemoryStoreError("版の番号が不正です") from e
        memory_id = values.get("id", "")
        self.server.store.restore(memory_id, version)
        self._redirect(self._link("/m", id=memory_id))


def _existing_ids(store: MemoryStore) -> set[str]:
    """読める記憶と、形式が壊れて読めないファイルの両方の id（上書きしないため）。

    Windows のファイル名は大文字小文字を区別しないので、小文字にそろえて返す。
    """
    memories, skipped = store.scan()
    ids = {m.id.casefold() for m in memories}
    ids.update(rel.casefold().removesuffix(".md") for rel, _ in skipped)
    return ids


def _fingerprint(mem: Memory) -> str:
    """編集画面を開いたときの内容の印。保存のときに、ほかで書き換えられていないか比べる。"""
    data = [mem.category, mem.title, mem.summary, mem.body, mem.tags, mem.links, mem.updated]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode("utf-8")).hexdigest()


def _form_values(values: dict[str, str]) -> dict[str, str]:
    """保存に失敗したとき、入力をそのまま入れ直すための値。"""
    keys = ("id", "category", "title", "summary", "tags", "links", "body", "base")
    return {k: values.get(k, "") for k in keys}


class MemoryWebServer(ThreadingHTTPServer):
    """記憶のページを出すサーバー。127.0.0.1 以外では待ち受けない。"""

    daemon_threads = True

    def __init__(self, store: MemoryStore, port: int = 0, token: str | None = None,
                 host: str = HOST) -> None:
        if host != HOST:
            raise ValueError(f"待ち受けるのは {HOST} だけです: {host}")
        self.store = store
        self.token = token or secrets.token_urlsafe(24)
        super().__init__((HOST, port), _Handler)

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.server_address[1]}/?t={quote(self.token)}"


def make_server(memory_dir: Path | str, embedder: Embedder | None = None, port: int = 0,
                token: str | None = None, host: str = HOST) -> MemoryWebServer:
    return MemoryWebServer(MemoryStore(memory_dir, embedder=embedder), port, token, host)


def main() -> None:
    from ai_memory.server import memory_dir_from_env

    arg = sys.argv[1] if len(sys.argv) > 1 else str(DEFAULT_PORT)
    try:
        port = int(arg)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        sys.exit(f"番号は 1〜65535 の数字で指定してください: {arg}")
    try:
        store = MemoryStore(memory_dir_from_env(), embedder=OllamaEmbedder())
    except (OSError, MemoryStoreError) as e:
        sys.exit(f"記憶フォルダを開けませんでした: {e}")
    try:
        server = MemoryWebServer(store, port)
    except OSError as e:
        sys.exit(f"番号 {port} で待ち受けられませんでした（ほかで使われているかもしれない）: {e}")
    print(f"記憶のページ：{server.url}")
    print("（この URL は合言葉付き。ほかの人に渡さない。止めるときは Ctrl+C）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
