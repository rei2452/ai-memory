"""2 プロセスが同じ記憶フォルダを同時に使っても、エラーも取りこぼしも起きないことを確かめる。

Claude Code と Claude Desktop が同時に ai-memory を起動する状況を想定する。
"""

from __future__ import annotations

import errno
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from ai_memory.store import ARCHIVE_DIR, INDEX_FILE, MemoryStore, MemoryStoreError, _ProcessLock

ROUNDS = 300  # 1 プロセスあたりの保存・削除の回数

# 1 プロセス分の作業。偶数回目の記憶は残し、奇数回目は保存したあと削除する。
# 保存のたびに読み直す。30 回に 1 回、2 プロセス共通のタイトルで id を省いて保存する
# （id の自動決定が重ならないことを確かめる）。
# 10 回に 1 回、検索と概要も行う（どちらも全件を読むので、毎回だと遅い）。
WORKER = """
import sys
from ai_memory.store import MemoryStore, MemoryStoreError

root, name, rounds = sys.argv[1], sys.argv[2], int(sys.argv[3])
store = MemoryStore(root)
errors = 0
for i in range(rounds):
    mid = f"knowledge/{name}-{i}"
    try:
        store.save(title=f"{name} {i}", category="knowledge", summary=f"{name}-{i}",
                   body="本文", memory_id=mid)
        assert store.read(mid).summary == f"{name}-{i}"
        if i % 2:
            store.delete(mid)
            try:
                store.read(mid)
                raise AssertionError(f"削除した {mid} が読める")
            except MemoryStoreError as e:
                if "見つかりません" not in str(e):
                    raise
        if i % 30 == 0:
            store.save(title="shared", category="knowledge", summary=f"共通 {name}-{i}")
        if i % 10 == 0:
            store.search(name)
            store.overview()
    except Exception as e:  # noqa: BLE001 どんな失敗も数える
        errors += 1
        print(f"{i}: {type(e).__name__}: {e}", file=sys.stderr)
print(errors)
"""


@pytest.mark.slow
def test_two_processes_save_and_delete_without_errors_or_loss(tmp_path: Path) -> None:
    root = tmp_path / "memories"
    MemoryStore(root)
    procs = [
        subprocess.Popen(  # noqa: S603 自分の Python で自分のコードを動かすだけ
            [sys.executable, "-c", WORKER, str(root), name, str(ROUNDS)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        for name in ("a", "b")
    ]
    for p in procs:
        out, err = p.communicate(timeout=600)
        assert p.returncode == 0, err
        assert out.strip() == "0", f"エラーが起きた:\n{err}"

    store = MemoryStore(root)
    kept = {f"knowledge/{n}-{i}" for n in ("a", "b") for i in range(0, ROUNDS, 2)}
    shared_count = 2 * len(range(0, ROUNDS, 30))
    shared = {"knowledge/shared"} | {f"knowledge/shared-{n}" for n in range(2, shared_count + 1)}
    kept |= shared
    assert {m.id for m in store.list_all()} == kept
    # id を省いた保存は、どちらのプロセスの分も別の id で残っている
    summaries = {store.read(mid).summary for mid in shared}
    assert len(summaries) == shared_count
    assert store.skipped_files() == []
    # 最後に書かれた概要が、最終状態と一致している（古い概要で上書きされていない）
    index = (root / INDEX_FILE).read_text(encoding="utf-8")
    listed = {line[3:].split("]", 1)[0] for line in index.splitlines() if line.startswith("- [")}
    assert listed == kept
    # 削除した記憶はすべてアーカイブにある
    archived = list((root / ARCHIVE_DIR / "knowledge").glob("*.md"))
    assert len(archived) == ROUNDS  # 2 プロセス × 半分
    # 書き込み途中の一時ファイルが残っていない
    assert list(root.rglob(".tmp-*")) == []
    # 履歴：操作 1 回につきコミット 1 つ。最初のコミットの分を 1 足す
    operations = 2 * (ROUNDS + len(range(1, ROUNDS, 2)) + len(range(0, ROUNDS, 30)))
    commits = subprocess.run(  # noqa: S603 git の決まった引数だけ
        ["git", "-C", str(root), "rev-list", "--count", "HEAD"],  # noqa: S607
        capture_output=True, text=True, check=True,
        env={k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")},
    ).stdout
    assert int(commits) == 1 + operations
    assert store.history("knowledge/a-1")[0].operation == "削除"


def test_lock_is_reentrant_in_same_thread(tmp_path: Path) -> None:
    lock = _ProcessLock(tmp_path / ".lock")
    with lock.hold(), lock.hold():
        pass
    with lock.hold():  # 外した後にもう一度取れる
        pass


def test_lock_blocks_other_holder_until_released(tmp_path: Path) -> None:
    path = tmp_path / ".lock"
    first = _ProcessLock(path)
    second = _ProcessLock(path)
    order: list[str] = []

    def take_second() -> None:
        with second.hold():
            order.append("second")

    with first.hold():
        t = threading.Thread(target=take_second)
        t.start()
        time.sleep(0.2)
        order.append("first-done")
    t.join(timeout=5)
    assert order == ["first-done", "second"]


def test_lock_timeout_gives_store_error(tmp_path: Path) -> None:
    path = tmp_path / ".lock"
    holder = _ProcessLock(path)
    waiter = _ProcessLock(path, timeout=0.2)
    with holder.hold(), pytest.raises(MemoryStoreError, match="少し待って"):
        with waiter.hold():
            pass


def test_lock_fails_fast_on_unexpected_os_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ロックの取り合い以外の OSError は、待たずにそのまま失敗にする。"""
    import ai_memory.store as store_module

    def broken(*_args: object) -> None:
        raise OSError(errno.EBADF, "bad file")

    target = "msvcrt.locking" if sys.platform == "win32" else "fcntl.flock"
    monkeypatch.setattr(target, broken)
    lock = store_module._ProcessLock(tmp_path / ".lock", timeout=10)
    start = time.monotonic()
    with pytest.raises(OSError) as info, lock.hold():
        pass
    assert info.value.errno == errno.EBADF
    assert time.monotonic() - start < 1


def test_store_retries_when_file_is_briefly_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ほかのアプリが一瞬ファイルを開いていて置き換えが断られても、やり直して成功する。"""
    import os

    real_replace = os.replace
    fails = {"left": 3}

    def flaky_replace(src: str | Path, dst: str | Path) -> None:
        if fails["left"]:
            fails["left"] -= 1
            raise PermissionError("busy")
        real_replace(src, dst)

    monkeypatch.setattr("ai_memory.store.os.replace", flaky_replace)
    store = MemoryStore(tmp_path / "memories")
    mem = store.save(title="t", category="profile", summary="s", memory_id="profile/x")
    assert store.read("profile/x").summary == mem.summary
