"""説明書と図解が、実際のコードと食い違っていないかを確かめる。"""

import json
import os
import re
from datetime import date
from html import unescape
from pathlib import Path

import pytest

from ai_memory.secrets import find_secrets
from ai_memory.store import CATEGORY_LABELS, MemoryStore
from ai_memory.vectors import OllamaEmbedder

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
PAGE = (ROOT / "docs" / "architecture.html").read_text(encoding="utf-8")


def test_every_module_is_in_the_diagram() -> None:
    modules = [p.name for p in (ROOT / "src" / "ai_memory").glob("[!_]*.py")]
    assert modules
    assert [name for name in modules if f"src/ai_memory/{name}" not in PAGE] == []


def test_hidden_parts_of_the_page_stay_hidden() -> None:
    """display を指定した部品は、この決まりがないと hidden を付けても見えてしまう。"""
    assert re.search(r"<button[^>]* hidden>", PAGE)
    assert "[hidden]{display:none!important}" in PAGE


def test_category_names_on_the_page_are_the_real_ones() -> None:
    shown = re.findall(r"<dt>([^<]+)<code>([a-z]+)</code></dt>", PAGE)
    assert {key: label for label, key in shown} == CATEGORY_LABELS
    strip = re.search(r'<div class="mq".*?</div>', PAGE, re.DOTALL)
    assert strip
    assert set(re.findall(r"<span>([^<]+)</span>", strip.group(0))) == set(CATEGORY_LABELS.values())


def sample_file() -> str:
    found = re.search(r"<pre><code>(---\n.*?)</code></pre>", PAGE, re.DOTALL)
    assert found
    return unescape(found.group(1))


def test_sample_file_on_the_page_is_what_is_really_saved(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m")
    store.save(
        title="ドラム洗濯機",
        category="possession",
        summary="型番は AB-1234",
        body="型番は AB-1234。2025年に購入。",
        tags=["家電", "洗濯機"],
        memory_id="possession/washing-machine",
        today=date(2026, 12, 21),
    )
    saved = tmp_path / "m" / "possession" / "washing-machine.md"
    assert saved.read_text(encoding="utf-8").strip() == sample_file().strip()


@pytest.mark.ollama
def test_scores_on_the_page_are_measured_ones(tmp_path: Path) -> None:
    lines = re.findall(r'<p class="ln"><b>([^<]+)</b><span>([^<]+)</span></p>', PAGE)
    words = re.findall(r'data-q="([^"]+)" data-hit="(\d)" data-s="([\d.]+)"', PAGE)
    listed = re.search(r'<ul class="res" id="res">(.*?)</ul>', PAGE)
    assert len(lines) == 4 and len(words) == 3 and listed
    titles = re.findall(r"<li>([^<]+)", listed.group(1))
    tags = re.findall(r"^- (.+)$", sample_file(), re.MULTILINE)
    store = MemoryStore(tmp_path / "m", embedder=OllamaEmbedder())
    for number, (title, summary) in enumerate(lines):
        store.save(
            title=title,
            category="possession",
            summary=summary,
            tags=tags if title == "ドラム洗濯機" else None,
            memory_id=f"possession/sample-{number}",
        )
    for word, hit, score in words:
        best = store.search_detailed(word).hits[0]
        assert best.title == titles[int(hit)]
        assert best.score == pytest.approx(float(score), abs=0.006)


def test_json_examples_can_be_read() -> None:
    examples = re.findall(r"```json\n(.*?)```", README, re.DOTALL)
    assert len(examples) == 3
    for example in examples:
        assert json.loads("{" + example + "}")


@pytest.mark.parametrize(
    "text", ["パスワードabcd1234", "パスワード correct-horse", "パスワードを hunter22 に変えた"]
)
def test_documented_misses_are_really_missed(text: str) -> None:
    """見逃すと書いた例を見つけられるようになったら、説明書も直す。"""
    assert f"「{text}」" in README
    assert find_secrets(text) == []


@pytest.mark.parametrize(
    ("term", "meaning"),
    [
        ("Markdown", "ただの文字のファイル"),
        ("Ollama", "AI のモデルを動かす無料の道具"),
        ("Git", "変更の履歴を残す道具"),
        ("MCP", "AI に道具を足すための共通の決まり"),
        ("uv", "部品を用意する道具"),
        ("Python", "ai-memory を動かすプログラム"),
        ("拡張ファイル", "ai-memory を足すためのファイル"),
        ("id", "記憶ごとの名前"),
        ("アーカイブ", "`_archive` に移し"),
        ("PowerShell", "文字で命令を打つ Windows の画面"),
        ("memory_", "AI が使う道具の名前"),
    ],
)
def test_terms_are_explained_where_they_first_appear(term: str, meaning: str) -> None:
    lines = [line for line in README.splitlines() if not line.startswith("**English summary**")]
    end = "" if term.endswith("_") else "(?![A-Za-z])"
    word = re.compile(rf"(?<![A-Za-z]){re.escape(term)}{end}")
    first = next(line for line in lines if word.search(line))
    assert meaning in first


def exists_exactly(path: str) -> bool:
    """Windows は大文字と小文字を区別しないが、GitHub は区別する。"""
    folder = ROOT
    for part in path.split("/"):
        if part not in os.listdir(folder):
            return False
        folder = folder / part
    return True


def test_links_inside_the_repository_are_not_broken() -> None:
    prose = re.sub(r"```.*?```", "", README, flags=re.DOTALL)
    # GitHub の決まり：小文字にし、記号を除き、空白を - にする
    anchors = {
        "#" + re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
        for title in re.findall(r"^#+ (.+)$", prose, re.MULTILINE)
    }
    links = [x for x in re.findall(r"\]\(([^)]+)\)", prose) if not x.startswith("https://")]
    assert links
    broken = [x for x in links if x not in anchors and (x[0] == "#" or not exists_exactly(x))]
    assert broken == []


def test_programs_the_plugin_needs_are_listed_as_requirements() -> None:
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    needed = [server["command"] for server in plugin["mcpServers"].values()]
    section = README.split("## 動く環境\n")[1].split("\n## ")[0]
    assert needed
    assert [name for name in needed if f"[{name}]" not in section] == []
