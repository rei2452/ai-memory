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


def _edit_by_hand(store: MemoryStore, old: str, new: str) -> str:
    """メモ帳などで knowledge/a を書き換えたことにする（まだ履歴に入っていない）。"""
    path = store.root / "knowledge" / "a.md"
    hand = path.read_text(encoding="utf-8").replace(old, new)
    path.write_text(hand, encoding="utf-8", newline="\n")
    return hand


def test_save_keeps_hand_edit_in_history(store: MemoryStore) -> None:
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    _edit_by_hand(store, "最初", "手で直した")
    saved = store.save(title="t", category="knowledge", summary="AI", memory_id="knowledge/a")
    assert saved.history_error is None
    entries = store.history("knowledge/a")
    assert [e.operation for e in entries] == ["保存", "手での変更（上書きの前に記録）", "保存"]
    store.restore("knowledge/a", 2)
    assert store.read("knowledge/a").summary == "手で直した"


def test_save_without_hand_edit_adds_no_extra_version(store: MemoryStore) -> None:
    _save(store, "a")
    _save(store, "b")
    assert [e.operation for e in store.history(MID)] == ["保存", "保存"]


@pytest.mark.parametrize("failure", ["no git", "time out", "prepare", "commit", "ignored"])
def test_save_keeps_a_copy_when_history_is_unavailable(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """手書きの中身を履歴に残せないときも、_archive に写しを残してから上書きする。"""
    from ai_memory.history import HistoryError

    ignored = failure == "ignored"
    if ignored:  # 利用者が履歴から外した記憶
        store.save(title="t", category="knowledge", summary="x", memory_id="knowledge/x")
        with (store.root / ".gitignore").open("a", encoding="utf-8") as f:
            f.write("a.md\n")
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    hand = _edit_by_hand(store, "最初", "手で直した")

    def broken(*_: object) -> None:
        raise HistoryError("失敗")

    if failure == "no git":
        monkeypatch.setenv("PATH", "")
    elif failure == "time out":
        monkeypatch.setattr(History.start_operation, "__defaults__", (0.0,))
    elif not ignored:
        name = "ensure_repo" if failure == "prepare" else "commit"
        monkeypatch.setattr(store._history, name, broken)  # noqa: SLF001
    saved = store.save(title="t", category="knowledge", summary="AI", memory_id="knowledge/a")
    assert saved.kept_copy == "_archive/knowledge/a.md"
    assert (store.root / saved.kept_copy).read_text(encoding="utf-8") == hand
    assert store.read("knowledge/a").summary == "AI"
    # 中身が変わらない保存と、新しい記憶では、写しを増やさない
    for name in ("a", "b"):
        again = store.save(
            title="t", category="knowledge", summary="AI", memory_id=f"knowledge/{name}")
        assert again.kept_copy is None


def test_save_refuses_when_no_copy_can_be_kept(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    hand = _edit_by_hand(store, "最初", "手で直した")
    (store.root / "_archive").write_text("", encoding="utf-8")  # フォルダを作れない
    monkeypatch.setenv("PATH", "")
    with pytest.raises(MemoryStoreError, match="上書きしませんでした"):
        store.save(title="t", category="knowledge", summary="AI", memory_id="knowledge/a")
    assert (store.root / "knowledge" / "a.md").read_text(encoding="utf-8") == hand


def test_half_written_copy_is_not_left(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")

    def disk_full(_: Path, dest: Path) -> None:
        dest.write_text("途中", encoding="utf-8")
        raise OSError("disk full")

    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr("ai_memory.store.shutil.copyfile", disk_full)
    with pytest.raises(MemoryStoreError, match="上書きしませんでした"):
        store.save(title="t", category="knowledge", summary="AI", memory_id="knowledge/a")
    assert [p for p in (store.root / "_archive").rglob("*") if p.is_file()] == []


def test_delete_keeps_hand_edit_in_history(store: MemoryStore) -> None:
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    _edit_by_hand(store, "最初", "手で直した")
    store.delete("knowledge/a")
    entries = store.history("knowledge/a")
    assert [e.operation for e in entries] == ["削除", "手での変更（削除の前に記録）", "保存"]
    store.restore("knowledge/a", 2)
    assert store.read("knowledge/a").summary == "手で直した"


def test_history_works_when_old_gitignore_cannot_be_fixed(store: MemoryStore) -> None:
    """前の版の .gitignore が読み取り専用で直せなくても、履歴は残せる。"""
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    ignore = store.root / ".gitignore"
    ignore.write_text("index.md\n", encoding="utf-8")
    ignore.chmod(0o444)
    try:
        _edit_by_hand(store, "最初", "手で直した")
        saved = store.save(title="t", category="knowledge", summary="AI", memory_id="knowledge/a")
        assert (saved.history_error, saved.kept_copy) == (None, None)
        assert store.history("knowledge/a")[1].operation == "手での変更（上書きの前に記録）"
        assert not (store.root / ".tmp-gitignore").exists()
    finally:
        ignore.chmod(0o666)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("old_folder", [False, True])
def test_memory_named_index_is_in_history(
    store: MemoryStore, old_folder: bool, newline: str
) -> None:
    """名前が index の記憶は、概要の index.md と同じファイル名でも履歴に入る。"""
    ignore = store.root / ".gitignore"
    if old_folder:  # 前の版が作り、利用者が 1 行足した .gitignore
        _save(store, "a")
        ignore.write_text(
            ".lock\n.vectors.json\nindex.md\n.tmp-*\nmy-index.md\n",
            encoding="utf-8", newline=newline,
        )
    for summary in ("最初", "二番目"):
        store.save(title="t", category="knowledge", summary=summary, memory_id="knowledge/index")
    store.restore("knowledge/index", 1)
    assert store.read("knowledge/index").summary == "最初"
    tracked = _git(store.root, "ls-files").splitlines()
    assert "knowledge/index.md" in tracked
    assert "index.md" not in tracked
    assert (store.root / "index.md").exists()
    if old_folder:
        assert ignore.read_bytes().decode().split(newline) == [
            ".lock", ".vectors.json", "/index.md", ".tmp-*", "my-index.md", ""]


@pytest.mark.parametrize("operation", ["save", "restore", "delete"])
def test_hand_edit_is_kept_after_changing_only_letter_case(
    store: MemoryStore, operation: str
) -> None:
    """Hand.md を hand.md に直して書き換えた中身も、履歴に残って戻せる。"""
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    if operation == "restore":  # 戻す先の版を作っておく
        store.save(title="t", category="knowledge", summary="前", memory_id="knowledge/hand")
        store.delete("knowledge/hand")
    folder = store.root / "knowledge"
    text = (folder / "a.md").read_text(encoding="utf-8")
    (folder / "Hand.md").write_text(text, encoding="utf-8", newline="\n")
    _save(store, "別の記憶")  # Hand.md の名前で履歴に入る
    (folder / "Hand.md").rename(folder / "hand.md")
    (folder / "hand.md").write_text(
        text.replace("最初", "手で直した"), encoding="utf-8", newline="\n")
    if operation == "save":
        store.save(title="t", category="knowledge", summary="AI", memory_id="knowledge/hand")
    elif operation == "restore":
        store.restore("knowledge/hand", 1)
        assert store.read("knowledge/hand").summary == "前"
    else:
        store.delete("knowledge/hand")
    entries = store.history("knowledge/hand")
    kept = next(e for e in entries if e.operation.endswith("前に記録）"))
    store.restore("knowledge/hand", kept.version)
    assert store.read("knowledge/hand").summary == "手で直した"


def test_deleted_hand_edit_can_be_restored_after_capitalizing_name(store: MemoryStore) -> None:
    """hand.md を Hand.md に変えて書き換えた中身も、削除の後に戻せる。"""
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/hand")
    folder = store.root / "knowledge"
    text = (folder / "hand.md").read_text(encoding="utf-8")
    (folder / "hand.md").rename(folder / "Hand.md")
    (folder / "Hand.md").write_text(
        text.replace("最初", "手で直した"), encoding="utf-8", newline="\n")
    store.delete("knowledge/hand")
    assert [e.exists for e in store.history("knowledge/hand")] == [False, True, True]
    store.restore("knowledge/hand", 2)
    assert store.read("knowledge/hand").summary == "手で直した"


def test_renamed_category_folder_does_not_pile_up_copies(store: MemoryStore) -> None:
    """分類フォルダの大文字小文字を手で変えても、履歴が続き、保存のたびに写しが増えない。"""
    for name in ("a", "b"):
        store.save(title="t", category="knowledge", summary="最初", memory_id=f"knowledge/{name}")
    (store.root / "knowledge").rename(store.root / "Knowledge")
    for summary in ("二番目", "三番目"):
        saved = store.save(
            title="t", category="knowledge", summary=summary, memory_id="knowledge/a")
        assert (saved.history_error, saved.kept_copy) == (None, None)
    assert len(store.history("knowledge/a")) == 3
    assert len(store.history("knowledge/b")) == 1


def _rewrite(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8", newline="\n")


def test_memory_added_to_capitalized_category_folder_keeps_history(store: MemoryStore) -> None:
    """git に Knowledge/d.md の名前で入った記憶も、履歴を引けて、手書きの版に戻せる。"""
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    (store.root / "knowledge").rename(store.root / "Knowledge")
    store.delete("knowledge/a")
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/d")
    _rewrite(store.root / "knowledge" / "d.md", "最初", "手で直した")
    store.delete("knowledge/d")
    assert [e.exists for e in store.history("knowledge/d")] == [False, True, True]
    store.restore("knowledge/d", 2)
    assert store.read("knowledge/d").summary == "手で直した"
    for summary in ("二番目", "三番目"):
        saved = store.save(
            title="t", category="knowledge", summary=summary, memory_id="knowledge/d")
        assert (saved.history_error, saved.kept_copy) == (None, None)


@pytest.mark.parametrize("name", ["Knowledge/hand.md", "knowledge/Hand.md"])
def test_capitalized_file_from_before_the_history_can_be_restored(
    store: MemoryStore, name: str
) -> None:
    """履歴を始める前から大文字まじりの名前で置いてあった記憶も、最初の版に戻せる。"""
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/hand")
    text = (store.root / "knowledge" / "hand.md").read_text(encoding="utf-8")
    root = store.root.parent / "other"
    (root / name).parent.mkdir(parents=True)
    (root / name).write_text(text, encoding="utf-8", newline="\n")
    other = MemoryStore(root)
    other.save(title="t", category="profile", summary="別", memory_id="profile/x")
    _rewrite(root / name, "最初", "手で直した")
    other.delete("knowledge/hand")
    assert [e.exists for e in other.history("knowledge/hand")] == [False, True, True]
    other.restore("knowledge/hand", 1)
    assert other.read("knowledge/hand").summary == "最初"


def test_renamed_by_git_mv_is_not_shown_as_deleted(store: MemoryStore) -> None:
    """名前の削除と追加が並ぶコミットも、中身のある版として戻せる。"""
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    git = History(store.root)
    for old, new in (("a.md", "A.md"), ("A.md", "a.md")):  # 削除が先に並ぶ向きと、後に並ぶ向き
        git._run("mv", f"knowledge/{old}", f"knowledge/{new}")  # noqa: SLF001
        git._run("commit", "-q", "-m", "rename")  # noqa: SLF001
    assert [e.exists for e in store.history("knowledge/a")] == [True, True, True]


def test_two_names_in_one_commit_do_not_hide_a_hand_edit(store: MemoryStore) -> None:
    """Hand.md と hand.md が両方とも git にあっても、戻せない中身を「残っている」とみなさない。"""
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/hand")
    path = store.root / "knowledge" / "hand.md"
    _rewrite(path, "最初", "手で直した")
    git = History(store.root)
    blob = git._run("hash-object", "-w", str(path)).stdout.decode().strip()  # noqa: SLF001
    git._run(  # noqa: SLF001
        "update-index", "--add", "--cacheinfo", f"100644,{blob},knowledge/Hand.md")
    git._run("commit", "-q", "-m", "two names")  # noqa: SLF001
    saved = store.save(title="t", category="knowledge", summary="AI", memory_id="knowledge/hand")
    kept = next(
        (e for e in store.history("knowledge/hand") if e.operation.endswith("前に記録）")), None)
    if kept is None:  # 履歴に残せないときは、写しが残る
        assert saved.kept_copy is not None
        assert "手で直した" in (store.root / saved.kept_copy).read_text(encoding="utf-8")
    else:
        store.restore("knowledge/hand", kept.version)
        assert store.read("knowledge/hand").summary == "手で直した"


def test_file_opened_by_another_app_for_a_moment_makes_no_copy(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ウイルス対策などが一瞬だけファイルを開いていても、余分な写しを作らない。"""
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    real = History._is_kept  # noqa: SLF001
    calls: list[str] = []

    def busy_once(self: History, rel_path: str) -> bool:
        calls.append(rel_path)
        if len(calls) == 1:
            raise PermissionError("busy")
        return real(self, rel_path)

    monkeypatch.setattr(History, "_is_kept", busy_once)
    saved = store.save(title="t", category="knowledge", summary="AI", memory_id="knowledge/a")
    assert len(calls) == 2 and saved.kept_copy is None


def test_works_in_a_sha256_repository(tmp_path: Path) -> None:
    """中身の番号が SHA-256 の git（Git 3.0 からの既定の予定）でも、履歴を残して戻せる。"""
    root = tmp_path / "sha256"
    root.mkdir()
    _git(root, "init", "-q", "--object-format=sha256")
    store = MemoryStore(root)
    for summary in ("最初", "二番目", "三番目"):
        saved = store.save(
            title="t", category="knowledge", summary=summary, memory_id="knowledge/a")
        assert (saved.history_error, saved.kept_copy) == (None, None)
    store.restore("knowledge/a", 1)
    assert store.read("knowledge/a").summary == "最初"


def test_save_keeps_a_copy_when_git_reports_no_change(store: MemoryStore) -> None:
    """分類フォルダの中に別の .git があり、git が変更を知らせないときも、写しを残す。"""
    store.save(title="t", category="knowledge", summary="最初", memory_id="knowledge/a")
    text = (store.root / "knowledge" / "a.md").read_text(encoding="utf-8")
    folder = store.root / "project"
    folder.mkdir(exist_ok=True)
    _git(folder, "init", "-q")
    (folder / "b.md").write_text(text, encoding="utf-8", newline="\n")
    saved = store.save(title="t", category="project", summary="AI", memory_id="project/b")
    assert saved.kept_copy == "_archive/project/b.md"
    assert (store.root / saved.kept_copy).read_text(encoding="utf-8") == text
