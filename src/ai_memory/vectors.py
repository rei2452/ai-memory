"""意味の近さで記憶を探すための埋め込み（ベクトル）を扱う。MCP にも store にも依存しない。

埋め込みは PC の Ollama（127.0.0.1）で作り、記憶フォルダの .vectors.json に保存する。
中身が変わった記憶だけを作り直す。Ollama が使えないときは EmbedderUnavailable を出し、
呼び出し側はキーワード検索だけで答える。
"""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import urllib.error
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

VECTORS_FILE = ".vectors.json"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "bge-m3"
# プロキシを一切使わない opener
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_LOCAL_HOSTS = frozenset({"127.0.0.1", "::1"})


class EmbedderUnavailable(RuntimeError):
    """埋め込みを作れなかった（Ollama が動いていない、モデルがないなど）。"""


class Embedder(Protocol):
    """文章のリストから、同じ順番で埋め込みのリストを作るもの。"""

    model: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class OllamaEmbedder:
    """PC の Ollama の /api/embed を使う埋め込み。PC の外には通信しない。"""

    def __init__(
        # 待ち時間：Ollama がモデルを読み込んでいない最初の 1 回は 20 秒ほどかかるため 60 秒
        self, base_url: str = DEFAULT_OLLAMA_URL, model: str = DEFAULT_MODEL, timeout: float = 60.0
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme != "http" or parts.hostname not in _LOCAL_HOSTS:
            raise ValueError(
                f"Ollama の接続先は PC の中（127.0.0.1）だけにしてください: {base_url}"
            )
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        payload = json.dumps({"model": self.model, "input": texts}).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310  接続先は __init__ で 127.0.0.1 に限っている
            f"{self.base_url}/api/embed",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            # プロキシの設定（環境変数やレジストリ）を使わない。PC の外に記憶が出ないようにするため
            with _OPENER.open(request, timeout=self.timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise EmbedderUnavailable(
                f"Ollama が埋め込みを作れなかった"
                f"（HTTP {e.code}。モデル {self.model} がないかもしれない）"
            ) from e
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as e:
            raise EmbedderUnavailable("Ollama に接続できなかった") from e
        except ValueError as e:
            raise EmbedderUnavailable("Ollama の応答を読めなかった") from e
        vectors = data.get("embeddings") if isinstance(data, dict) else None
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise EmbedderUnavailable("Ollama の応答の形が想定と違った")
        try:
            return [[float(x) for x in v] for v in vectors]
        except (TypeError, ValueError) as e:
            raise EmbedderUnavailable("Ollama の応答の形が想定と違った") from e


def cosine(a: list[float], b: list[float]) -> float:
    """コサイン類似度。どちらかが 0 ベクトルなら 0。"""
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class VectorCache:
    """.vectors.json の中身。model が変わったら全部作り直す。"""

    model: str
    items: dict[str, tuple[str, list[float]]]  # id → (中身のハッシュ, 埋め込み)

    @classmethod
    def load(cls, path: Path, model: str) -> VectorCache:
        """読めない・形が違う・モデルが違うときは空のキャッシュを返す（作り直せるので）。"""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls(model, {})
        if not isinstance(data, dict) or data.get("model") != model:
            return cls(model, {})
        raw = data.get("items")
        items: dict[str, tuple[str, list[float]]] = {}
        if isinstance(raw, dict):
            for key, value in raw.items():
                if (
                    isinstance(value, dict)
                    and isinstance(value.get("hash"), str)
                    and isinstance(value.get("vector"), list)
                ):
                    try:
                        items[str(key)] = (value["hash"], [float(x) for x in value["vector"]])
                    except (TypeError, ValueError):
                        continue
        return cls(model, items)

    def to_json(self) -> str:
        items: dict[str, Any] = {
            key: {"hash": h, "vector": vec} for key, (h, vec) in sorted(self.items.items())
        }
        return json.dumps({"model": self.model, "items": items}, ensure_ascii=False)


def refresh(
    cache: VectorCache, documents: dict[str, str], embedder: Embedder, dim: int | None = None
) -> tuple[VectorCache, bool]:
    """documents（id → 埋め込む文章）に合わせて、変わった記憶だけ埋め込みを作り直す。

    戻り値は（新しいキャッシュ, 中身が変わったか）。Ollama が使えなければ
    EmbedderUnavailable をそのまま出す。dim を渡すと、次元が違う埋め込み（同じ名前で
    別の版のモデルを入れ直した場合など）も作り直す。
    """
    stale = [
        key for key, text in documents.items()
        if key not in cache.items
        or cache.items[key][0] != content_hash(text)
        or (dim is not None and len(cache.items[key][1]) != dim)
    ]
    removed = [key for key in cache.items if key not in documents]
    if not stale and not removed:
        return cache, False
    items = {key: value for key, value in cache.items.items() if key in documents}
    if stale:
        vectors = embedder.embed([documents[key] for key in stale])
        for key, vector in zip(stale, vectors, strict=True):
            items[key] = (content_hash(documents[key]), vector)
    return VectorCache(cache.model, items), True


def rank(
    cache: VectorCache, query_vector: list[float], keys: Iterable[str], threshold: float
) -> list[tuple[str, float]]:
    """keys のうち、類似度が threshold 以上のものを類似度の高い順に返す。"""
    scored = [
        (key, cosine(query_vector, cache.items[key][1])) for key in keys if key in cache.items
    ]
    return sorted(
        ((key, score) for key, score in scored if score >= threshold),
        key=lambda pair: (-pair[1], pair[0]),
    )

