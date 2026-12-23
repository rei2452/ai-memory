"""テストで使う一時的な git リポジトリ。名前やアドレスはすべて架空のもの。"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1] / ".githooks"
NOREPLY = "123+octo@users.noreply.github.com"
# 一覧の 2〜4 行目が個人の言葉、5 行目が公開してよい言葉
WORDS = """\
# テスト用の架空の一覧
やまだ太郎
yamada77
XY-1234Z  # 持ち物の型番
!yamada77-dev
"""


class Repo:
    """一時フォルダの git リポジトリと、その送り先。"""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "repo"
        self.remote = folder / "remote.git"
        self.words = folder / "words.txt"
        self.words.write_text(WORDS, encoding="utf-8")
        self.path.mkdir()
        self.git("init", "-q", "-b", "main")
        with (self.path / ".git" / "config").open("a", encoding="utf-8") as config:
            config.write(f"[user]\n\tname = octo\n\temail = {NOREPLY}\n")
            config.write(f"[personalinfo]\n\twords = {self.words.as_posix()}\n")

    def run(
        self, *args: str, hooks: bool = False, plain: bool = False
    ) -> subprocess.CompletedProcess[str]:
        """git を実行する。hooks が偽ならフックを通さない（検査をすり抜けた状態を作るため）。

        plain なら core.hooksPath を渡さず、リポジトリの設定のまま動かす。
        """
        path = HOOKS if hooks else self.path / "no-hooks"
        options = [] if plain else ["-c", f"core.hooksPath={path.as_posix()}"]
        return subprocess.run(
            ["git", *options, *args],
            cwd=self.path,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def git(self, *args: str) -> str:
        """フックを通さずに git を実行し、出力を返す。失敗したらテストを止める。"""
        done = self.run(*args)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def add(self, files: dict[str, str | bytes]) -> None:
        """ファイルを書いて git add する。"""
        for name, content in files.items():
            path = self.path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode() if isinstance(content, str) else content)
        self.git("add", "-A")

    def commit(self, files: dict[str, str | bytes], *options: str, message: str = "変更") -> None:
        self.add(files)
        self.git("commit", "-q", "--allow-empty", "-m", message, *options)

    def push(self, *refs: str, hooks: bool = True) -> subprocess.CompletedProcess[str]:
        """送り先（なければ作る）へ送る。"""
        if not self.remote.exists():
            self.git("init", "-q", "--bare", "-b", "main", str(self.remote))
            self.git("remote", "add", "origin", str(self.remote))
        return self.run("push", "origin", *refs, hooks=hooks)


@pytest.fixture(autouse=True)
def _own_git_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """その PC の git の設定と、フックの中で動くときに git が渡す値を、テストに持ち込まない。"""
    for name in list(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _own_git_settings: None) -> Repo:
    made = Repo(tmp_path)
    monkeypatch.chdir(made.path)
    return made
