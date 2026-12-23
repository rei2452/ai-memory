"""記憶の履歴のテスト。すべて一時フォルダで行い、実データには触らない。"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from ai_memory.history import History
from ai_memory.store import MemoryStore, MemoryStoreError

GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="git がない")
MID = "possession/washing-machine"


def _git(root: Path, *args: str) -> str:
    assert GIT is not None
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    return subprocess.run(  # noqa: S603 テスト用に git を決まった引数で呼ぶだけ
        [GIT, "-C", str(root), *args], capture_output=True, text=True, check=True, env=env,
        encoding="utf-8",
    ).stdout


def _save(store: MemoryStore, summary: str) -> None:
    mem = store.save(title="洗濯機", category="possession", summary=summary, memory_id=MID)
    assert mem.history_error is None


@pytest.fixture
def store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(tmp_path / "memories")


def test_save_overwrite_delete_then_restore(store: MemoryStore) -> None:
    _save(store, "NA-LX129C")
    _save(store, "NA-LX129D")
    moved = store.delete(MID)
    assert moved.history_error is None

    entries = store.history(MID)
    assert [e.version for e in entries] == [3, 2, 1]  # 新しい順
    assert [e.operation for e in entries] == ["削除", "保存", "保存"]
    assert [e.exists for e in entries] == [False, True, True]
    assert all(len(e.date) == len("2026-12-21 21:30:05") for e in entries)

    restored = store.restore(MID, 1)  # 上書き前の内容に戻す（消した記憶も戻せる）
    assert restored.history_error is None
    assert restored.summary == "NA-LX129C"
    assert store.read(MID).summary == "NA-LX129C"
    assert "[possession/washing-machine]" in store.overview()

    entries = store.history(MID)
    assert len(entries) == 4  # 戻した操作も履歴に残る
    assert entries[0].version == 4
    assert entries[0].operation == "元に戻す（v1 の内容へ）"

    store.restore(MID, 2)  # 戻し直すこともできる
    assert store.read(MID).summary == "NA-LX129D"


def test_restore_rejects_missing_or_deleted_version(store: MemoryStore) -> None:
    _save(store, "a")
    store.delete(MID)
    with pytest.raises(MemoryStoreError, match="版 5 はありません"):
        store.restore(MID, 5)
    with pytest.raises(MemoryStoreError, match="削除した時点"):
        store.restore(MID, 2)
    with pytest.raises(MemoryStoreError, match="履歴がありません"):
        store.history("possession/none-such")
    with pytest.raises(MemoryStoreError, match="id は"):
        store.history("../x/y")


def test_lock_and_vectors_are_not_in_history(store: MemoryStore) -> None:
    (store.root / ".vectors.json").write_text("{}", encoding="utf-8")
    _save(store, "a")
    tracked = _git(store.root, "ls-files").split()
    assert ".lock" not in tracked
    assert ".vectors.json" not in tracked
    assert "possession/washing-machine.md" in tracked
    assert ".gitignore" in tracked


def test_no_remote_is_configured(store: MemoryStore) -> None:
    _save(store, "a")
    assert _git(store.root, "remote").strip() == ""
    assert History(store.root).remotes() == []


def test_existing_memories_become_first_commit(tmp_path: Path) -> None:
    """git のない既存の記憶フォルダは、初回の操作で今の中身が最初のコミットになる。"""
    root = tmp_path / "memories"
    (root / "profile").mkdir(parents=True)
    (root / "profile" / "name.md").write_text(
        "---\ntitle: 呼び名\nsummary: たろう\n---\n", encoding="utf-8"
    )
    store = MemoryStore(root)
    assert not (root / ".git").exists()  # 作るだけでは git を作らない
    _save(store, "a")
    assert _git(root, "log", "--format=%s").split("\n")[:2] == ["save " + MID, "init"]
    entries = store.history("profile/name")
    assert [(e.version, e.operation) for e in entries] == [(1, "履歴を始めた時点の内容")]


def test_hand_placed_file_goes_into_next_commit(store: MemoryStore) -> None:
    _save(store, "a")
    (store.root / "profile").mkdir()
    (store.root / "profile" / "name.md").write_text(
        "---\ntitle: 呼び名\nsummary: たろう\n---\n", encoding="utf-8"
    )
    _save(store, "b")
    entries = store.history("profile/name")
    assert [e.operation for e in entries] == [f"手での変更（save {MID} のときに記録）"]


def test_every_operation_makes_one_commit(store: MemoryStore) -> None:
    _save(store, "a")
    _save(store, "a")  # 中身が変わらなくても 1 つ数える
    store.delete(MID)
    count = int(_git(store.root, "rev-list", "--count", "HEAD"))
    assert count == 1 + 3  # 最初のコミット + 操作 3 回


def test_save_succeeds_without_git(store: MemoryStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    mem = store.save(title="洗濯機", category="possession", summary="a", memory_id=MID)
    assert mem.history_error == "履歴を残せなかった: git が見つかりません"
    assert store.read(MID).summary == "a"
    moved = store.delete(MID)
    assert moved.history_error == "履歴を残せなかった: git が見つかりません"
    assert not (store.root / ".git").exists()
    with pytest.raises(MemoryStoreError, match="履歴を使えません: git が見つかりません"):
        store.history(MID)


def test_save_succeeds_when_commit_fails(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(store, "a")
    (store.root / ".git" / "HEAD").write_text("garbage", encoding="utf-8")  # git を壊す
    mem = store.save(title="洗濯機", category="possession", summary="b", memory_id=MID)
    assert mem.history_error is not None
    assert mem.history_error.startswith("履歴を残せなかった: ")
    assert store.read(MID).summary == "b"


def test_stale_index_lock_is_removed(store: MemoryStore) -> None:
    """git が途中で止まって index.lock が残っても、次の操作で履歴を残せる。"""
    _save(store, "a")
    (store.root / ".git" / "index.lock").write_text("", encoding="utf-8")
    _save(store, "b")
    assert len(store.history(MID)) == 2


def test_git_env_of_outer_repo_is_ignored(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """コミット前フックの中のように GIT_DIR などがあっても、記憶フォルダの git を使う。"""
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere" / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "elsewhere" / "index"))
    _save(store, "a")
    assert len(store.history(MID)) == 1
    assert not (tmp_path / "elsewhere").exists()


def test_history_is_used_only_by_store() -> None:
    """依存のルール：history は ai_memory のほかのモジュールに依存せず、store からだけ呼ぶ。"""
    import re

    src = Path(__file__).resolve().parents[1] / "src" / "ai_memory"
    pattern = re.compile(r"^(?:from|import) ai_memory\.(\w+)", re.MULTILINE)
    users = {
        p.stem
        for p in src.glob("*.py")
        if "history" in pattern.findall(p.read_text(encoding="utf-8"))
    }
    assert users == {"store"}
    assert pattern.findall((src / "history.py").read_text(encoding="utf-8")) == []


def test_git_time_budget_is_shorter_than_lock_wait() -> None:
    """git が固まっても、ロックを待つ相手が時間切れになる前に手放す。"""
    from ai_memory import history, store

    assert history.OPERATION_BUDGET * 2 <= store.LOCK_TIMEOUT


def test_save_succeeds_when_git_runs_out_of_time(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(store, "a")
    monkeypatch.setattr("ai_memory.history.OPERATION_BUDGET", 0.0)
    monkeypatch.setattr(History.start_operation, "__defaults__", (0.0,))
    mem = store.save(title="洗濯機", category="possession", summary="b", memory_id=MID)
    assert mem.history_error == "履歴を残せなかった: git の処理が時間内に終わりませんでした"
    assert store.read(MID).summary == "b"


def test_repo_without_first_commit_recovers(store: MemoryStore) -> None:
    """init の後、最初のコミットの前に止まった .git でも、次の操作で履歴を残せる。"""
    _git(store.root, "init", "-q")
    _save(store, "a")
    subjects = _git(store.root, "log", "--format=%s").split()
    assert subjects[-1] == "init"
    assert [e.operation for e in store.history(MID)] == ["保存"]


def test_restore_to_same_content_does_nothing(store: MemoryStore) -> None:
    """今と同じ内容の版に戻すときは、書かず、履歴にも残さない。"""
    _save(store, "a")
    _save(store, "b")
    before = _git(store.root, "rev-list", "--count", "HEAD")
    result = store.restore(MID, 2)  # 版 2 は今の内容
    assert result.unchanged is True
    assert result.history_error is None
    assert result.summary == "b"
    assert _git(store.root, "rev-list", "--count", "HEAD") == before
    assert [e.version for e in store.history(MID)] == [2, 1]

    changed = store.restore(MID, 1)  # 違う内容なら今までどおり戻して残す
    assert changed.unchanged is False
    assert store.read(MID).summary == "a"
    assert len(store.history(MID)) == 3


@pytest.mark.parametrize("version", [True, False, "1", 1.0, None])
def test_restore_rejects_non_integer_version(store: MemoryStore, version: object) -> None:
    _save(store, "a")
    with pytest.raises(MemoryStoreError, match="版は整数で指定してください"):
        store.restore(MID, version)  # type: ignore[arg-type]
    assert len(store.history(MID)) == 1


def test_user_global_git_settings_are_ignored(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """利用者全体の git の設定（~/.gitconfig、~/.config/git/ignore と attributes）を読まない。

    そこに *.md の除外などがあっても、記憶は必ず履歴に入り、属性も付かない。
    """
    home = tmp_path / "home"
    home.mkdir()
    ignore = tmp_path / "global-ignore"
    ignore.write_text("*.md\n.gitignore\n", encoding="utf-8")
    attributes = tmp_path / "global-attributes"
    attributes.write_text("*.md text eol=crlf\n", encoding="utf-8")
    (home / ".gitconfig").write_text(
        f"[core]\n\texcludesFile = {ignore.as_posix()}\n"
        f"\tattributesFile = {attributes.as_posix()}\n"
        # -c で上書きされない値。これが見えないことで ~/.gitconfig 自体を読んでいないと分かる
        "[aimemorytest]\n\tmarker = from-global\n",
        encoding="utf-8",
    )
    xdg = tmp_path / "xdg"
    (xdg / "git").mkdir(parents=True)
    (xdg / "git" / "ignore").write_text("*.md\n", encoding="utf-8")
    (xdg / "git" / "attributes").write_text("*.md text eol=crlf\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))

    _save(store, "a")
    tracked = _git(store.root, "ls-files").split()
    assert "possession/washing-machine.md" in tracked
    assert ".gitignore" in tracked
    assert len(store.history(MID)) == 1
    attrs = History(store.root)._run("check-attr", "-a", "possession/washing-machine.md")
    assert attrs.stdout.strip() == b""
    # 読まれた設定は、記憶フォルダの .git/config と -c の値だけ（全体・システムの設定はない）
    listed = History(store.root)._run("config", "--list", "--show-scope").stdout.decode()
    scopes = {line.split("\t", 1)[0] for line in listed.splitlines() if line}
    assert scopes <= {"local", "command"}, listed
    assert "aimemorytest.marker" not in listed


# ---- 元に戻す前に、手で書いた中身を履歴に残す ----


def test_restore_keeps_hand_edit_in_history(store: MemoryStore) -> None:
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    store.save(title="t", category="knowledge", summary="二番目", memory_id="knowledge/a")
    # 版 2 のあと、メモ帳で書き換えた（まだ履歴に入っていない）
    path = store.root / "knowledge" / "a.md"
    hand = path.read_text(encoding="utf-8").replace("summary: 二番目", "summary: 手で直した")
    path.write_text(hand, encoding="utf-8", newline="\n")

    store.restore("knowledge/a", 1)
    assert store.read("knowledge/a").summary == "最初"
    entries = store.history("knowledge/a")
    assert [e.operation for e in entries[:2]] == ["元に戻す（v1 の内容へ）",
                                                   "手での変更（元に戻す前に記録）"]
    # 手で書いた中身は、記録された版から戻せる
    store.restore("knowledge/a", entries[1].version)
    assert store.read("knowledge/a").summary == "手で直した"


def test_restore_without_hand_edit_adds_no_extra_version(store: MemoryStore) -> None:
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    store.save(title="t", category="knowledge", summary="二番目", memory_id="knowledge/a")
    store.restore("knowledge/a", 1)
    assert [e.version for e in store.history("knowledge/a")] == [3, 2, 1]


def test_restore_keeps_unreadable_hand_file(store: MemoryStore) -> None:
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    store.save(title="t", category="knowledge", summary="二番目", memory_id="knowledge/a")
    path = store.root / "knowledge" / "a.md"
    path.write_bytes("壊れた手書き".encode("cp932"))
    store.restore("knowledge/a", 1)
    hand_version = store.history("knowledge/a")[1]
    assert hand_version.operation == "手での変更（元に戻す前に記録）"
    from ai_memory.history import History

    shas = store._history_entries("knowledge/a")[1]  # noqa: SLF001  記録された中身を直接確かめる
    assert History(store.root).show(shas[1], "knowledge/a.md") == "壊れた手書き".encode("cp932")


def test_restore_refuses_when_hand_edit_cannot_be_recorded(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ai_memory.history import HistoryError

    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    store.save(title="t", category="knowledge", summary="二番目", memory_id="knowledge/a")
    path = store.root / "knowledge" / "a.md"
    hand = path.read_text(encoding="utf-8").replace("二番目", "手で直した")
    path.write_text(hand, encoding="utf-8", newline="\n")

    def broken(message: str) -> None:
        raise HistoryError("git commit に失敗しました")

    monkeypatch.setattr(store._history, "commit", broken)  # noqa: SLF001
    with pytest.raises(MemoryStoreError, match="戻しませんでした"):
        store.restore("knowledge/a", 1)
    assert path.read_text(encoding="utf-8") == hand


def test_restore_after_hand_delete_records_it(store: MemoryStore) -> None:
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    (store.root / "knowledge" / "a.md").unlink()  # メモ帳などで消した
    store.restore("knowledge/a", 1)
    assert store.read("knowledge/a").summary == "最初"
    entries = store.history("knowledge/a")
    assert entries[1].operation == "手での変更（元に戻す前に記録）" and not entries[1].exists
