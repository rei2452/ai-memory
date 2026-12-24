"""記憶ファイルの読み書きと概要（index.md）の生成。MCP には依存しない。"""

from __future__ import annotations

import errno
import json
import math
import operator
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

import yaml

from ai_memory.history import INIT_MESSAGE, History, HistoryError
from ai_memory.secrets import find_secrets
from ai_memory.vectors import (
    VECTORS_FILE,
    EmbedderUnavailable,
    VectorCache,
    content_hash,
    rank,
    refresh,
)

# server は store だけを使う（依存のルール）ので、server が使う埋め込みの型もここから渡す
from ai_memory.vectors import Embedder as Embedder  # noqa: E402
from ai_memory.vectors import OllamaEmbedder as OllamaEmbedder  # noqa: E402

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

_T = TypeVar("_T")

CATEGORIES: tuple[str, ...] = ("profile", "preference", "possession", "knowledge", "project")
CATEGORY_LABELS: dict[str, str] = {
    "profile": "プロフィール",
    "preference": "好み・考え方",
    "possession": "持ち物",
    "knowledge": "知識・手順",
    "project": "プロジェクト・決定事項",
}
ARCHIVE_DIR = "_archive"
INDEX_FILE = "index.md"
LOCK_FILE = ".lock"
# ロックを待つ最長の秒数。1 回の操作は記憶の全件を読んで概要を作り直す程度（数百件で 0.1 秒前後）
# なので、30 秒待っても取れないのは、ほかのプロセスが止まっているなどの異常とみなす。
# 待つ間は MCP サーバーの応答も止まるが、異常時だけなので許容する。
LOCK_TIMEOUT = 30.0
# .lock の中でロックする場所。本体の場所は変えない（前の版と同時に動いても、排他が効くように）
_LOCK_BYTE = 0
_NEXT_BYTE = 1  # 「次の番」の印。待っている 1 つだけが持つ
# ロックの取り合い（ほかのプロセスが持っている）を表す errno。これ以外の OSError はすぐ失敗にする
_LOCK_BUSY_ERRNOS = frozenset(
    {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, getattr(errno, "EDEADLOCK", errno.EDEADLK)}
)
_RETRY_DELAYS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5)  # 秒。ほかのアプリが一瞬ファイルを開いていたとき
_OPERATION_LABELS = {"save": "保存", "delete": "削除",
                     "before-restore": "手での変更（元に戻す前に記録）",
                     "before-delete": "手での変更（削除の前に記録）",
                     "before-save": "手での変更（上書きの前に記録）"}
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class MemoryStoreError(ValueError):
    """記憶の操作で起きた、利用者に返してよいエラー。"""


@dataclass
class Memory:
    id: str
    title: str
    summary: str
    body: str = ""
    tags: list[str] = field(default_factory=list)
    created: str = ""
    updated: str = ""
    links: list[str] = field(default_factory=list)  # ほかの記憶の id か URL

    @property
    def category(self) -> str:
        return self.id.split("/", 1)[0]


@dataclass
class SavedMemory(Memory):
    """保存・元に戻すの結果。履歴を残せなかったときは history_error に理由が入る。

    unchanged は、元に戻すで指定した版が今の内容と同じだったため、何もしなかったこと。
    kept_copy は、上書き前の中身を履歴に残せず、代わりに残した写しの場所（相対パス）。
    """

    history_error: str | None = None
    unchanged: bool = False
    kept_copy: str | None = None


@dataclass
class Archived:
    """削除（アーカイブへの移動）の結果。"""

    path: str  # 移動先の、記憶フォルダからの相対パス
    history_error: str | None = None  # 履歴を残せなかったときの理由


@dataclass
class HistoryEntry:
    """記憶 1 件の変更 1 つ。version は古い順に 1 から振る番号。"""

    version: int
    date: str
    operation: str
    exists: bool  # この版の時点で記憶があったか（削除の版では False）


@dataclass
class SearchHit:
    id: str
    title: str
    summary: str
    tags: list[str]
    match: str = "キーワード"  # どちらで当たったか（"キーワード" か "意味"）
    score: float | None = None  # 意味で当たったときの類似度


@dataclass
class SearchResult:
    hits: list[SearchHit]
    semantic_used: bool  # 意味の近さでも探したか
    note: str | None = None  # 意味で探せなかった理由など、利用者に伝えること


# 意味で当たったとみなす類似度の下限。bge-m3 とテスト用の記憶 7 件で試し、ねらいの記憶が
# 0.46〜0.67、関係のない言葉（「車」「天気」）の最大が 0.40〜0.51 だった。値だけでは分けきれない
# ので、下限は低めにして件数を絞り、AI が memory_read で確かめる前提にした。
SEMANTIC_THRESHOLD = 0.45
# 意味で当たったものの最大件数
SEMANTIC_LIMIT = 5
# 検索結果の最大件数（キーワードが空のときは制限しない）
SEARCH_LIMIT = 10
# 整理の候補（重複らしい組）とみなす類似度の下限。bge-m3 で、同じ内容の言い換えの組が
# 0.83〜0.88、似ているが別の内容の組（コーヒーと紅茶の好み）が 0.78 だった
TIDY_THRESHOLD = 0.80
# 「同じ内容ではない」と判断して候補から外した組の記録
TIDY_DISMISSED_FILE = ".tidy-dismissed.json"


@dataclass
class TidyPair:
    a: str
    b: str
    score: float
    title_a: str = ""
    title_b: str = ""


@dataclass
class TidyResult:
    pairs: list[TidyPair]
    note: str | None = None  # 候補を出せなかった理由など


def _check_category(category: str) -> None:
    if category not in CATEGORIES:
        raise MemoryStoreError(
            f"分類が不正です: {category!r}（使える分類: {', '.join(CATEGORIES)}）"
        )


def _text(value: object) -> str:
    """値を文字列にする。空の値（None）は空文字にする。"""
    return "" if value is None else str(value)


def _one_line(text: object) -> str:
    """改行や連続する空白を 1 つの空白にまとめる（概要を 1 行に保つため）。"""
    return " ".join(_text(text).split())


def _clean_tags(tags: object) -> list[str]:
    """タグを 1 行の文字列のリストにそろえる。文字列 1 つなら 1 個のタグとして扱う。

    空の値（None）と空白だけのタグは捨てる。
    """
    if tags is None:
        return []
    items: list[object] = list(tags) if isinstance(tags, list | tuple) else [tags]
    return [t for t in (_one_line(x) for x in items) if t]


def _is_url(link: str) -> bool:
    return link.startswith(("http://", "https://"))


@dataclass
class LinkTarget:
    target: str  # 記憶の id か URL
    title: str | None  # つながり先の記憶のタイトル（URL や、見つからないときは None）
    is_url: bool


@dataclass
class Links:
    outgoing: list[LinkTarget]  # この記憶がつないでいる先
    backlinks: list[tuple[str, str]]  # この記憶をつないでいる記憶（id, タイトル）


def _check_encodable(**fields: object) -> None:
    """UTF-8 で書けない文字（単独のサロゲートなど）を含む値を、書き込む前に断る。"""
    for name, value in fields.items():
        values = value if isinstance(value, list) else [value]
        for v in values:
            try:
                _text(v).encode("utf-8")
            except UnicodeEncodeError as e:
                raise MemoryStoreError(f"{name} に UTF-8 で保存できない文字が含まれています") from e


def _check_no_secrets(**fields: object) -> None:
    """秘密情報らしき文字列を含む値を断る。エラーには種類と欄の名前だけを書き、値は書かない。"""
    found: dict[str, list[str]] = {}
    for name, value in fields.items():
        values = value if isinstance(value, list) else [value]
        for v in values:
            for kind in find_secrets(_text(v)):
                found.setdefault(kind, [])
                if name not in found[kind]:
                    found[kind].append(name)
    if found:
        detail = "、".join(f"{kind}（{', '.join(names)}）" for kind, names in found.items())
        raise MemoryStoreError(
            f"秘密情報らしき文字列が含まれているため保存しませんでした: {detail}。"
            "その部分を除いてから保存してください"
        )


def _unit(vector: list[float]) -> list[float]:
    """長さを 1 にそろえたベクトル（0 ベクトルはそのまま）。"""
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector] if norm else vector


def _haystack(mem: Memory) -> str:
    """検索と埋め込みに使う、記憶 1 件の文章（タイトル・概要・タグ・本文）。"""
    return "\n".join([mem.title, mem.summary, " ".join(mem.tags), mem.body])


def _embedding_text(mem: Memory) -> str:
    """埋め込みを作る文章。本文は入れない（入れると要点がぼやけ、試験でねらいの記憶の順位が下がった）。"""
    tags = f"（{' '.join(mem.tags)}）" if mem.tags else ""
    return f"{mem.title}：{mem.summary}{tags}"


def _normalize_body(body: object) -> str:
    """本文の改行を LF にそろえ、末尾の空白・改行を取り除く。"""
    return _text(body).replace("\r\n", "\n").replace("\r", "\n").rstrip()


def _slugify(title: str) -> str:
    """タイトルから英数字の名前を作る。作れなければ空文字を返す。"""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:64].rstrip("-")


def _retry_on_permission_error(action: Callable[[], _T]) -> _T:
    """PermissionError のときだけ、少し待って何度かやり直す。

    Windows では、ほかのアプリ（エディタ、ウイルス対策、検索の索引など）がファイルを
    一瞬開いているだけで、置き換えや読み込みが PermissionError になるため。
    """
    for delay in _RETRY_DELAYS:
        try:
            return action()
        except PermissionError:
            time.sleep(delay)
    return action()


class _ProcessLock:
    """記憶フォルダの .lock ファイルを使う、プロセスをまたいだ排他ロック。

    同じスレッドからは入れ子で取れる（save の中で rebuild_index を呼ぶため）。
    """

    def __init__(self, path: Path, timeout: float = LOCK_TIMEOUT) -> None:
        self.path = path
        self.timeout = timeout
        self._thread_lock = threading.RLock()
        self._depth = 0
        self._fd: int | None = None

    @contextmanager
    def hold(self) -> Iterator[None]:
        with self._thread_lock:
            if self._depth == 0:
                self._fd = self._acquire()
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
                if self._depth == 0 and self._fd is not None:
                    self._release(self._fd)
                    self._fd = None

    def _acquire(self) -> int:
        fd = _retry_on_permission_error(lambda: os.open(self.path, os.O_RDWR | os.O_CREAT))
        deadline = time.monotonic() + self.timeout
        try:
            if sys.platform == "win32":
                # 先に「次の番」を取ってから本体を待つ。手放した相手がすぐ取り直そうとしても、
                # 「次の番」を待つことになるので、「次の番」を持つ側が先に進める。
                # 3 つ以上が待つとき、「次の番」を取る順は決まっていない
                self._wait(fd, _NEXT_BYTE, deadline)
                try:
                    self._wait(fd, _LOCK_BYTE, deadline)
                finally:
                    self._unlock(fd, _NEXT_BYTE)
            else:
                self._wait(fd, _LOCK_BYTE, deadline)
        except BaseException:
            os.close(fd)
            raise
        return fd

    @staticmethod
    def _wait(fd: int, byte: int, deadline: float) -> None:
        while True:
            try:
                if sys.platform == "win32":
                    os.lseek(fd, byte, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError as e:
                if e.errno not in _LOCK_BUSY_ERRNOS:
                    raise
                if time.monotonic() >= deadline:
                    raise MemoryStoreError(
                        "ほかの操作が終わらないため、記憶フォルダを使えません。少し待って"
                        "やり直してください"
                    ) from e
                time.sleep(0.005)

    @staticmethod
    def _unlock(fd: int, byte: int) -> None:
        if sys.platform == "win32":
            os.lseek(fd, byte, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)

    def _release(self, fd: int) -> None:
        try:
            self._unlock(fd, _LOCK_BYTE)
        finally:
            os.close(fd)


class MemoryStore:
    """記憶フォルダを扱う。

    ファイルに触る操作は、記憶フォルダの .lock で 1 つずつ順に行う。Claude Code と
    Claude Desktop のように複数のプロセスが同じフォルダを使っても、置き換えの競合で
    失敗したり、概要が古いまま残ったりしないようにするため。
    """

    def __init__(self, root: Path | str, embedder: Embedder | None = None) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = _ProcessLock(self.root / LOCK_FILE)
        self._history = History(self.root)
        # None なら意味の近さでは探さない（キーワード検索だけ）
        self._embedder = embedder

    # ---- パスと id ----
    def _validate_id(self, memory_id: str) -> tuple[str, str]:
        parts = str(memory_id).split("/")
        if len(parts) != 2:
            raise MemoryStoreError(f"id は「分類/名前」の形にしてください: {memory_id!r}")
        category, name = parts
        _check_category(category)
        if not _NAME_RE.fullmatch(name):
            raise MemoryStoreError(
                f"名前は半角英小文字・数字・ハイフン（64 文字以内）にしてください: {name!r}"
            )
        return category, name

    def _path_of(self, memory_id: str) -> Path:
        category, name = self._validate_id(memory_id)
        path = (self.root / category / f"{name}.md").resolve()
        if not path.is_relative_to(self.root):
            raise MemoryStoreError(f"記憶フォルダの外は扱えません: {memory_id!r}")
        return path

    # ---- ファイル形式 ----
    @staticmethod
    def _render(mem: Memory) -> str:
        meta: dict[str, Any] = {
            "id": mem.id,
            "title": mem.title,
            "summary": mem.summary,
            "tags": list(mem.tags),
            "created": mem.created,
            "updated": mem.updated,
        }
        if mem.links:  # つながりのない記憶は、前と同じ形のまま書く
            meta["links"] = list(mem.links)
        front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
        return f"---\n{front}\n---\n{_normalize_body(mem.body)}\n"

    @staticmethod
    def _parse(text: str, memory_id: str) -> Memory:
        bad = MemoryStoreError(f"記憶ファイルの形式が不正です: {memory_id}")
        if not text.startswith("---\n"):
            raise bad
        if text.endswith("\n---"):
            text += "\n"  # 閉じの --- の後に改行がない（本文なし）
        end = text.find("\n---\n", 3)
        if end == -1:
            raise bad
        try:
            meta = yaml.safe_load(text[4:end]) or {}
        except yaml.YAMLError as e:
            raise bad from e
        if not isinstance(meta, dict):
            raise bad
        return Memory(
            id=memory_id,
            title=_one_line(meta.get("title", "")),
            summary=_one_line(meta.get("summary", "")),
            body=_normalize_body(text[end + len("\n---\n") :]),
            tags=_clean_tags(meta.get("tags")),
            created=_text(meta.get("created")),
            updated=_text(meta.get("updated")),
            links=_clean_tags(meta.get("links")),  # 手で書いたファイルは、検査せず 1 行にそろえる
        )

    def _load(self, path: Path, memory_id: str) -> Memory:
        try:
            text = _retry_on_permission_error(path.read_bytes).decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise MemoryStoreError(f"記憶ファイルが UTF-8 ではありません: {memory_id}") from e
        return self._parse(text.replace("\r\n", "\n").replace("\r", "\n"), memory_id)

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".md")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            _retry_on_permission_error(lambda: os.replace(tmp, path))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # ---- 操作 ----
    def save(
        self,
        title: str,
        category: str,
        summary: str,
        body: str = "",
        tags: list[str] | None = None,
        memory_id: str | None = None,
        today: date | None = None,
        links: list[str] | None = None,
    ) -> SavedMemory:
        """記憶を保存する。

        memory_id を渡すとその id で上書き（なければ新規作成）。省くとタイトルから id を作る。
        title・summary・tags の改行は空白にする。本文は改行を LF にそろえ、末尾の空白を取る。
        秘密情報らしき文字列（secrets.find_secrets）があれば、何も書かずに断る。
        保存先に読めない手書きのファイル（形式が壊れている、名前の大文字小文字が違うなど）が
        あれば、上書きせずに断る（中身が空なら上書きする）。
        手書きの中身がまだ履歴にないときは、先に履歴へ残す。git が使えないなどで、履歴に
        残っていると確かめられないときは、_archive/ に写しを残してから上書きする。
        links はほかの記憶の id か URL（http/https）のリスト。None なら今のつながりを残し、
        空のリストならつながりを消す（概要の更新のたびに、つながりを渡し直さなくてよいように）。
        """
        _check_encodable(title=title, summary=summary, body=body)
        # 保存されるときの形（1 行にまとめた形）で調べる。改行で「口座」と数字を分けても通さない
        # id はファイル名と履歴に残るので、渡されたときは同じように調べる
        _check_no_secrets(
            id="" if memory_id is None else memory_id,
            title=_one_line(title),
            summary=_one_line(summary),
            tags=_clean_tags(tags),
            body=body,
            links=_clean_tags(links),
        )
        with self._lock.hold():
            ready = self._prepare_history()
            mem, copy = self._save(
                title, category, summary, body, tags, memory_id, today, links,
                has_history=ready is None,
            )
            error = self._record(ready, f"save {mem.id}")
            return SavedMemory(**vars(mem), history_error=error, kept_copy=copy)

    def _save(
        self,
        title: str,
        category: str,
        summary: str,
        body: str,
        tags: list[str] | None,
        memory_id: str | None,
        today: date | None,
        links: list[str] | None = None,
        *,
        has_history: bool,
    ) -> tuple[Memory, str | None]:
        """記憶を書き、その記憶と、上書き前の写しを残したときはその場所を返す。"""
        # title・summary・body の UTF-8 と秘密情報は、呼び出し元の save がロックの前に調べている
        clean_tags = _clean_tags(tags)
        _check_encodable(tags=clean_tags)
        title = _one_line(title)
        summary = _one_line(summary)
        if not title:
            raise MemoryStoreError("タイトルが空です")
        if not summary:
            raise MemoryStoreError("概要（summary）が空です")
        day = (today or date.today()).isoformat()
        # つながりの形は、新しい id を確保する（空ファイルを作る）前に調べる
        self._check_links(None, links)

        reserved = False
        overwrites = False  # 中身のあるファイルを上書きするか
        copy: str | None = None
        inherited: list[str] | None = None  # links を省いたときに、今のファイルから引き継ぐつながり
        if memory_id is None:
            _check_category(category)
            memory_id = self._new_id(category, title)
            reserved = True
            created = day
        else:
            id_category, _ = self._validate_id(memory_id)
            if id_category != category:
                raise MemoryStoreError(
                    f"id の分類（{id_category}）と category（{category}）が一致しません"
                )
            path = self._path_of(memory_id)
            created = day
            if path.exists():
                old = self._load_for_overwrite(path, memory_id)
                if old is not None:
                    overwrites = True
                    created = old.created or day
                    if links is None:
                        inherited = old.links
        try:
            # 自分自身へのつながりは、id が決まってから調べる（確保した id と同じ場合もある）
            # 引き継いだつながりは調べ直さない（手で書いた値もそのまま残す）
            clean_links = (
                self._check_links(memory_id, links) if inherited is None else list(inherited)
            )
            mem = Memory(
                id=memory_id,
                title=title,
                summary=summary,
                body=_normalize_body(body),
                tags=clean_tags,
                created=created,
                updated=day,
                links=clean_links,
            )
            text = self._render(mem)
            if (
                overwrites
                and (not has_history or self._record_hand_edit(memory_id, "save") is not None)
                and self._read_text_or_none(self._path_of(memory_id)) != text
            ):
                copy = self._copy_to_archive(memory_id)
            self._atomic_write(self._path_of(memory_id), text)
        except BaseException:
            if reserved:
                self._path_of(memory_id).unlink(missing_ok=True)  # 確保した空ファイルを残さない
            raise
        self.rebuild_index()
        return mem, copy

    def _load_for_overwrite(self, path: Path, memory_id: str) -> Memory | None:
        """上書きする前に、今のファイルを読む。読めない手書きの中身は消さずに断る。

        手で書いた中身は履歴に入っていないことがあり、上書きすると戻せないため。
        空のファイルは失うものがないので None を返して上書きを許す。
        """
        # Windows では大文字小文字だけ違う名前（Hand.md、hand.MD など）も同じファイルになり、
        # resolve() はディスク上の名前を返す。id から決まる名前とそのまま比べる
        expected = f"{memory_id.split('/', 1)[1]}.md"
        try:
            names = {p.name for p in path.parent.iterdir()}
        except OSError as e:
            raise MemoryStoreError(f"記憶のフォルダを読めませんでした: {e}") from e
        if expected not in names:
            other = path.name
            raise MemoryStoreError(
                f"id「{memory_id}」の保存先に、名前の大文字小文字だけが違うファイル"
                f"（{other}）があります。上書きすると手書きの中身が消えるので保存しませんでした。"
                "別の id で保存するか、利用者にそのファイルを確かめてもらってください。")
        if not path.is_file():
            raise MemoryStoreError(
                f"id「{memory_id}」の保存先に、ファイルではないもの（フォルダなど）があります。"
                "別の id で保存するか、利用者に確かめてもらってください。")
        try:
            if path.stat().st_size == 0:
                return None
            return self._load(path, memory_id)
        except (MemoryStoreError, OSError) as e:
            raise MemoryStoreError(
                f"id「{memory_id}」の保存先に、読めないファイルがあります（{e}）。"
                "上書きすると手書きの中身が消えるので保存しませんでした。"
                "別の id で保存するか、利用者にそのファイルを確かめてもらってください。"
            ) from e

    def _new_id(self, category: str, title: str) -> str:
        """新しい id を決め、空ファイルを排他作成して確保する（同時保存での上書きを防ぐ）。"""
        base = _slugify(title)[:58].rstrip("-") or "memory"
        candidate = f"{category}/{base}"
        n = 2
        while True:
            path = self._path_of(candidate)
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return candidate
            except FileExistsError:
                candidate = f"{category}/{base}-{n}"
                n += 1

    def read(self, memory_id: str) -> Memory:
        with self._lock.hold():
            # _path_of の resolve も、ほかのプロセスがファイルを作ったり消したりしている最中だと
            # Windows で誤った結果を返すことがあるため、ロックの中で呼ぶ
            path = self._path_of(memory_id)
            if not path.exists():
                raise MemoryStoreError(f"記憶が見つかりません: {memory_id}")
            return self._load(path, memory_id)

    def list_all(self) -> list[Memory]:
        """読める記憶をすべて返す。形式が不正なファイルは飛ばす。"""
        return self._scan()[0]

    def scan(self) -> tuple[list[Memory], list[tuple[str, str]]]:
        """読める記憶と、読めなかったファイルを、1 回の走査でまとめて返す。"""
        return self._scan()

    def skipped_files(self) -> list[tuple[str, str]]:
        """分類フォルダにあるのに読めなかった .md ファイルの（相対パス, 理由）を返す。"""
        return self._scan()[1]

    def _scan(self) -> tuple[list[Memory], list[tuple[str, str]]]:
        with self._lock.hold():
            return self._scan_unlocked()

    def _scan_unlocked(self) -> tuple[list[Memory], list[tuple[str, str]]]:
        memories: list[Memory] = []
        skipped: list[tuple[str, str]] = []
        for category in CATEGORIES:
            folder = self.root / category
            if not folder.is_dir():
                continue
            for path in sorted(folder.glob("*.md")):
                if path.name.startswith(".tmp-"):
                    continue  # 書き込み途中の一時ファイル
                try:
                    if path.stat().st_size == 0:
                        continue  # 新規保存で確保しただけの空ファイル（書き込み前）。中身もない
                except OSError:
                    continue
                memory_id = f"{category}/{path.stem}"
                rel = f"{category}/{path.name}"
                if not _NAME_RE.fullmatch(path.stem):
                    reason = "ファイル名が規則（半角英小文字・数字・ハイフン）に合わない"
                    skipped.append((rel, reason))
                    continue
                try:
                    memories.append(self._load(path, memory_id))
                except MemoryStoreError:
                    skipped.append((rel, "形式が不正か、UTF-8 ではない"))
                except OSError:
                    skipped.append((rel, "ファイルを読めない"))
        return memories, skipped

    def search(self, query: str, category: str | None = None) -> list[SearchHit]:
        """search_detailed の結果のうち、当たった記憶だけを返す。"""
        return self.search_detailed(query, category).hits

    def search_detailed(self, query: str, category: str | None = None) -> SearchResult:
        """キーワードと意味の近さを組み合わせて記憶を探す。

        - キーワード：空白区切りの言葉がすべて含まれる記憶（大文字小文字は区別しない）。先に並べる。
        - 意味：埋め込みの類似度が SEMANTIC_THRESHOLD 以上の記憶。キーワードで当たったものを除き、
          類似度の高い順に後ろに並べる。合わせて最大 SEARCH_LIMIT 件。
        - キーワードが空なら、分類内（分類の指定がなければ全体）の記憶をすべて返す
          （件数の制限なし）。
        - 埋め込みを作れないとき（Ollama が動いていないなど）は、キーワードだけで答え、
          note に理由を書く。
        """
        if category is not None:
            _check_category(category)
        words = [w.casefold() for w in str(query).split()]
        everything = self.list_all()
        memories = [m for m in everything if category is None or m.category == category]
        keyword_hits = []
        for m in memories:
            haystack = _haystack(m).casefold()
            if all(w in haystack for w in words):
                keyword_hits.append(SearchHit(m.id, m.title, m.summary, list(m.tags)))
        if not words:
            return SearchResult(keyword_hits, semantic_used=False)
        more = len(keyword_hits) - SEARCH_LIMIT
        more_note = (
            f"キーワードで当たった記憶はほかに {more} 件ある。言葉を足して絞ってください"
            if more > 0 else None
        )
        if self._embedder is None:
            return SearchResult(keyword_hits[:SEARCH_LIMIT], semantic_used=False, note=more_note)
        try:
            ranked = self._semantic_rank(
                self._embedder, " ".join(str(query).split()), everything, memories
            )
        except EmbedderUnavailable as e:
            return SearchResult(
                keyword_hits[:SEARCH_LIMIT],
                semantic_used=False,
                note="。".join(
                    n for n in (f"{e}ため、キーワード検索だけで答えた", more_note) if n
                ),
            )
        seen = {h.id for h in keyword_hits}
        by_id = {m.id: m for m in memories}
        semantic_hits = [
            SearchHit(
                key, by_id[key].title, by_id[key].summary, list(by_id[key].tags),
                match="意味", score=round(score, 3),
            )
            for key, score in ranked
            if key not in seen
        ][:SEMANTIC_LIMIT]
        return SearchResult(
            (keyword_hits + semantic_hits)[:SEARCH_LIMIT], semantic_used=True, note=more_note
        )

    def _semantic_rank(
        self, embedder: Embedder, query: str, everything: list[Memory], candidates: list[Memory]
    ) -> list[tuple[str, float]]:
        """全記憶の埋め込みを最新にしてから、candidates を query に意味が近い順に返す。

        埋め込みを作る（Ollama を呼ぶ）間はロックを持たない。.vectors.json は作り直せる
        キャッシュなので、2 つのプロセスが同時に書いても、どちらかの正しい中身が残ればよい。
        書き込みそのものは、ほかの置き換えとぶつからないようにロックの中で行う。
        """
        path = self.root / VECTORS_FILE
        documents = {m.id: _embedding_text(m) for m in everything}
        query_vector = embedder.embed([query])[0]
        cache, changed = refresh(
            VectorCache.load(path, embedder.model), documents, embedder, dim=len(query_vector)
        )
        if changed:
            self._write_vector_cache(cache)
        return rank(cache, query_vector, (m.id for m in candidates), SEMANTIC_THRESHOLD)

    def _write_vector_cache(self, cache: VectorCache) -> None:
        """埋め込みのキャッシュを書く。書けなくても（ほかのソフトがつかんでいる、ディスクが
        満杯など）検索や整理は続ける。次の呼び出しで、また作り直して書き込みを試す。"""
        try:
            with self._lock.hold():
                self._atomic_write(self.root / VECTORS_FILE, cache.to_json())
        except (OSError, MemoryStoreError):
            pass

    # ---- つながり ----
    def _check_links(self, memory_id: str | None, links: list[str] | None) -> list[str]:
        """つながりの値を調べ、重なりを除いて返す。id は規則に合わなければ断る。

        つながり先の記憶がまだないことは許す（読むときに「見つからない」と添える）。
        """
        clean: list[str] = []
        for link in _clean_tags(links):
            if _is_url(link):
                try:
                    netloc = urlsplit(link).netloc
                except ValueError:  # 「http://[」のように、ほかの部分も読めない URL
                    netloc = ""
                if any(c.isspace() for c in link) or not netloc:
                    raise MemoryStoreError(f"URL の形が不正です（空白やホストのない URL）: {link}")
            else:
                self._validate_id(link)
                if link == memory_id:
                    raise MemoryStoreError("記憶を自分自身にはつなげません")
            if link not in clean:
                clean.append(link)
        _check_encodable(links=clean)
        return clean

    def links(self, memory_id: str) -> Links:
        """記憶のつながり先（タイトル付き）と、この記憶をつないでいる記憶を返す。"""
        mem = self.read(memory_id)
        everything = self.list_all()
        titles = {m.id: m.title for m in everything}
        outgoing = [
            LinkTarget(link, None if _is_url(link) else titles.get(link), _is_url(link))
            for link in mem.links
            if link != mem.id  # 手で書いた自分自身へのつながりは出さない
        ]
        backlinks = [(m.id, m.title) for m in everything if mem.id in m.links and m.id != mem.id]
        return Links(outgoing, backlinks)

    # ---- 整理（重複の候補） ----
    def tidy_candidates(self, refresh_vectors: bool = True) -> TidyResult:
        """意味が非常に近い記憶の組（重複の候補）を、類似度の高い順に返す。

        refresh_vectors が False なら Ollama を呼ばず、保存済みの埋め込みだけで数える
        （概要のように、すぐ返したいとき用。中身が変わった記憶は数えない）。
        候補から外した組（tidy_dismiss）は出さない。
        """
        embedder = self._embedder
        if embedder is None:
            return TidyResult([], note="意味の近さを測れないため、整理の候補は出せない")
        memories = self.list_all()
        texts = {m.id: _embedding_text(m) for m in memories}
        cache = VectorCache.load(self.root / VECTORS_FILE, embedder.model)
        if refresh_vectors:
            try:
                cache, changed = refresh(cache, texts, embedder)
            except EmbedderUnavailable as e:
                return TidyResult([], note=f"{e}ため、整理の候補は出せない")
            if changed:
                self._write_vector_cache(cache)
        # 中身が変わった記憶の古い埋め込みは使わない。長さを 1 にそろえておき、組ごとには
        # 内積だけを計算する（会話の最初の概要で毎回呼ぶので、組の数だけ掛かる計算を軽くする）。
        # 次元の違う埋め込みが混ざっていたら、その組は計算しない（検索のときに作り直される）
        vectors = {
            key: _unit(cache.items[key][1])
            for key in sorted(texts)
            if key in cache.items and cache.items[key][0] == content_hash(texts[key])
        }
        titles = {m.id: m.title for m in memories}
        dismissed = self._load_dismissed()
        keys = list(vectors)
        pairs = []
        for i, a in enumerate(keys):
            va = vectors[a]
            for b in keys[i + 1:]:
                vb = vectors[b]
                if len(va) != len(vb) or (a, b) in dismissed:
                    continue
                score = sum(map(operator.mul, va, vb))
                if score >= TIDY_THRESHOLD:
                    pairs.append(TidyPair(a, b, round(score, 3), titles[a], titles[b]))
        pairs.sort(key=lambda p: (-p.score, p.a, p.b))
        return TidyResult(pairs)

    def tidy_dismiss(self, id1: str, id2: str) -> None:
        """2 件の記憶の組を、整理の候補から外す（以後は出さない）。"""
        a, b = sorted([self.read(id1).id, self.read(id2).id])
        if a == b:
            raise MemoryStoreError("同じ記憶どうしは組にできません")
        with self._lock.hold():
            dismissed = self._load_dismissed()
            dismissed.add((a, b))
            data = {"pairs": [list(p) for p in sorted(dismissed)]}
            self._atomic_write(
                self.root / TIDY_DISMISSED_FILE, json.dumps(data, ensure_ascii=False, indent=1)
            )

    def _load_dismissed(self) -> set[tuple[str, str]]:
        """候補から外した組を読む。ファイルがない・壊れているときは空とみなす。"""
        try:
            data = json.loads((self.root / TIDY_DISMISSED_FILE).read_text(encoding="utf-8"))
            pairs = data["pairs"]
            return {(str(p[0]), str(p[1])) for p in pairs if len(p) == 2}
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return set()

    def delete(self, memory_id: str) -> Archived:
        """記憶を _archive/ に移し、移動先の相対パスを返す。"""
        with self._lock.hold():
            ready = self._prepare_history()
            if ready is None and self._path_of(memory_id).exists():
                # 残せなくても、中身は _archive/ に移るので消えない
                self._record_hand_edit(memory_id, "delete")
            path = self._delete(memory_id)
            return Archived(path, self._record(ready, f"delete {memory_id}"))

    def _delete(self, memory_id: str) -> str:
        path = self._path_of(memory_id)
        if not path.exists():
            raise MemoryStoreError(f"記憶が見つかりません: {memory_id}")
        dest = self._archive_path(memory_id)
        _retry_on_permission_error(lambda: os.replace(path, dest))
        self.rebuild_index()
        return dest.relative_to(self.root).as_posix()

    def _copy_to_archive(self, memory_id: str) -> str:
        """今のファイルの写しを _archive/ に残し、その相対パスを返す。残せなければ断る。"""
        try:
            dest = self._archive_path(memory_id)
            tmp = dest.with_name(f".tmp-{dest.name}")  # 途中で失敗した写しを、正しい写しに見せない
            try:
                _retry_on_permission_error(lambda: shutil.copyfile(self._path_of(memory_id), tmp))
                _retry_on_permission_error(lambda: os.replace(tmp, dest))
            finally:
                tmp.unlink(missing_ok=True)
        except OSError as e:
            raise MemoryStoreError(
                f"今の中身の写しを残せなかったので、上書きしませんでした: {e}") from e
        return dest.relative_to(self.root).as_posix()

    def _archive_path(self, memory_id: str) -> Path:
        """_archive/ の中の、まだ使われていない保存先を返す。"""
        category, name = self._validate_id(memory_id)
        dest_dir = self.root / ARCHIVE_DIR / category
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{name}.md"
        n = 2
        while dest.exists():
            dest = dest_dir / f"{name}-{n}.md"
            n += 1
        return dest

    # ---- 履歴 ----
    def _prepare_history(self) -> str | None:
        """操作の前に、記憶フォルダの git を用意する（なければ作り、今の中身を最初のコミットに）。

        操作の後で作ると、その操作の変更が最初のコミットに混ざってしまうため。
        失敗しても例外にせず、理由を返す（操作自体は続ける）。
        """
        try:
            self._history.start_operation()
            self._history.ensure_repo()
        except HistoryError as e:
            return f"履歴を残せなかった: {e}"
        except OSError as e:
            return f"履歴を残せなかった: {type(e).__name__}"
        return None

    def _record(self, prepare_error: str | None, message: str) -> str | None:
        """今の状態を履歴にコミットする。失敗しても例外にせず、理由を返す（保存は成功させる）。"""
        if prepare_error is not None:
            return prepare_error
        try:
            self._history.commit(message)
        except HistoryError as e:
            return f"履歴を残せなかった: {e}"
        except OSError as e:
            return f"履歴を残せなかった: {type(e).__name__}"
        return None

    def _record_hand_edit(self, memory_id: str, operation: str) -> str | None:
        """最後の履歴の後に手で書いた中身を、操作の前に履歴へ残す。残せないときは理由を返す。"""
        try:
            rel = self._rel_path(memory_id)
            _retry_on_permission_error(
                lambda: self._history.keep(rel, f"before-{operation} {memory_id}")
            )
        except (HistoryError, OSError) as e:
            return str(e)
        return None

    def _rel_path(self, memory_id: str) -> str:
        """履歴で使う名前。ディスク上の大文字小文字に合わせず、いつも id のとおりにする。"""
        self._path_of(memory_id)  # id の形と、記憶フォルダの外でないことを確かめる
        return f"{memory_id}.md"

    def history(self, memory_id: str) -> list[HistoryEntry]:
        """記憶 1 件の変更の一覧を新しい順に返す。消した記憶も id で引ける。"""
        with self._lock.hold():
            self._history.start_operation()
            return self._history_entries(memory_id)[0]

    def _history_entries(self, memory_id: str) -> tuple[list[HistoryEntry], list[str]]:
        rel = self._rel_path(memory_id)
        try:
            commits = self._history.log(rel)
        except (HistoryError, OSError) as e:
            raise MemoryStoreError(f"履歴を使えません: {e}") from e
        if not commits:
            raise MemoryStoreError(f"履歴がありません: {memory_id}")
        own = {f"{op} {memory_id}": label for op, label in _OPERATION_LABELS.items()}
        entries: list[HistoryEntry] = []
        shas: list[str] = []
        total = len(commits)
        for i, c in enumerate(commits):
            if c.subject in own:
                operation = own[c.subject]
            elif c.subject.startswith(f"restore {memory_id} "):
                operation = f"元に戻す（{c.subject.rsplit(' ', 1)[1]} の内容へ）"
            elif c.subject == INIT_MESSAGE:
                operation = "履歴を始めた時点の内容"
            else:
                operation = f"手での変更（{c.subject} のときに記録）"
            entries.append(HistoryEntry(total - i, c.date, operation, c.status != "D"))
            shas.append(c.sha)
        return entries, shas

    def restore(self, memory_id: str, version: int) -> SavedMemory:
        """記憶を指定した版の内容に戻す。戻したこと自体も履歴に 1 つの変更として残す。

        指定した版が今の内容と同じなら、何も書かず、履歴にも残さない（unchanged=True）。
        """
        # bool は int の一種なので、True が版 1 として通らないよう先に断る
        if isinstance(version, bool) or not isinstance(version, int):
            raise MemoryStoreError(f"版は整数で指定してください: {version!r}")
        with self._lock.hold():
            self._history.start_operation()
            entries, shas = self._history_entries(memory_id)
            index = next((i for i, e in enumerate(entries) if e.version == version), None)
            if index is None:
                raise MemoryStoreError(
                    f"版 {version} はありません（{memory_id} の版は 1〜{len(entries)}）"
                )
            if not entries[index].exists:
                raise MemoryStoreError(
                    f"版 {version} は削除した時点なので、中身がありません。その前の版を"
                    "指定してください"
                )
            rel = self._rel_path(memory_id)
            try:
                raw = self._history.show(shas[index], rel)
            except (HistoryError, OSError) as e:
                raise MemoryStoreError(f"履歴を使えません: {e}") from e
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError as e:
                raise MemoryStoreError(f"版 {version} は UTF-8 ではないため戻せません") from e
            mem = self._parse(text.replace("\r\n", "\n").replace("\r", "\n"), memory_id)
            path = self._path_of(memory_id)
            if path.exists() and self._read_text_or_none(path) == text:
                return SavedMemory(**vars(mem), unchanged=True)
            # 最後の履歴の後に手で書いた中身は、戻すと消えて取り返せない。残せないときは断る
            reason = self._record_hand_edit(memory_id, "restore")
            if reason is not None:
                raise MemoryStoreError(
                    f"今の中身を履歴に残せなかったので、戻しませんでした: {reason}")
            self._atomic_write(self._path_of(memory_id), text)
            self.rebuild_index()
            error = self._record(None, f"restore {memory_id} v{version}")
            return SavedMemory(**vars(mem), history_error=error)

    @staticmethod
    def _read_text_or_none(path: Path) -> str | None:
        """ファイルを UTF-8 の文字列で読む。読めなければ None（内容が違うものとして扱う）。"""
        try:
            return _retry_on_permission_error(path.read_bytes).decode("utf-8-sig")
        except (OSError, UnicodeDecodeError):
            return None

    # ---- 概要 ----
    def overview(self) -> str:
        """概要を作り直して返す（手で置いたファイルもすぐ反映するため）。"""
        return self.rebuild_index()

    def rebuild_index(self) -> str:
        with self._lock.hold():
            return self._rebuild_index()

    def _rebuild_index(self) -> str:
        memories, skipped = self._scan()
        lines = [
            "# 記憶の概要",
            "",
            "自動生成。手で編集しない。詳細は memory_read(id) で読む。",
        ]
        for category in CATEGORIES:
            items = [m for m in memories if m.category == category]
            if not items:
                continue
            lines += ["", f"## {CATEGORY_LABELS[category]}（{category}）"]
            for m in items:
                tag_text = f"（{', '.join(m.tags)}）" if m.tags else ""
                lines.append(f"- [{m.id}] {m.title}：{m.summary}{tag_text}")
        if not memories:
            lines += ["", "まだ記憶はありません。"]
        if skipped:
            lines += [
                "",
                "## 読めなかったファイル",
                "次のファイルは一覧・検索に含まれていません。利用者に直し方を伝えてください。",
            ]
            lines += [f"- {_one_line(rel)}：{reason}" for rel, reason in skipped]
        text = "\n".join(lines) + "\n"
        self._atomic_write(self.root / INDEX_FILE, text)
        return text
