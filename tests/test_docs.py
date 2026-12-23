"""説明書と図解が、実際のコードと食い違っていないかを確かめる。"""

import json
import re
from pathlib import Path

import pytest

from ai_memory.secrets import find_secrets

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_every_module_is_in_the_diagram() -> None:
    page = (ROOT / "docs" / "architecture.html").read_text(encoding="utf-8")
    modules = [p.name for p in (ROOT / "src" / "ai_memory").glob("[!_]*.py")]
    assert modules
    assert [name for name in modules if f"src/ai_memory/{name}" not in page] == []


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
