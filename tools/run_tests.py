"""テストをファイルごとに分けて同時に流す。記憶の履歴の git を待つ時間が長いので、その間に進める。

使い方：python tools/run_tests.py [--slow | --staged]
    --slow を付けると、時間のかかるテストも流す。--staged なら、これからコミットするものに
    記憶の書き込み処理（store.py）があるときだけ流す。1 つでも失敗したら終了コード 1。
"""

from __future__ import annotations

import argparse
import locale
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKERS = 4  # これより増やすと、プロセスの起動が込み合ってかえって遅くなる
STORE = "src/ai_memory/store.py"
NO_TESTS = 5  # pytest の終了コード：当てはまるテストがない


def run(job: tuple[Path, str]) -> bool | None:
    """1 つのファイルを流し、通ったかを返す。流すテストがなければ None。失敗は出力も見せる。"""
    path, mark = job
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", mark, str(path)]
    # pytest は、この PC の文字コードで出力する（UTF-8 とは限らない）
    code = locale.getencoding()
    done = subprocess.run(  # noqa: S603 決まった引数だけ
        cmd, cwd=ROOT, capture_output=True, encoding=code, errors="replace", check=False
    )
    lines = done.stdout.strip().splitlines()
    summary = lines[-1] if lines else "出力なし"
    # 流さない種類のテストしかないだけなら失敗ではない。テストが 1 件も書かれていなければ失敗
    if done.returncode == NO_TESTS and ("deselected" in summary or mark == "slow"):
        return None
    ok = done.returncode == 0
    print(f"{'OK  ' if ok else '失敗'} {path.name}（{mark}）{summary}", flush=True)
    if not ok:
        print(done.stdout + done.stderr, flush=True)
    return ok


def store_is_staged() -> bool:
    """これからコミットするものに store.py があるか。"""
    cmd = [shutil.which("git") or "git", "diff", "--cached", "--name-only", "--", STORE]
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, check=True)  # noqa: S603 決まった引数
    return bool(done.stdout.strip())


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="テストを同時に流す", allow_abbrev=False)
    parser.add_argument("--slow", action="store_true")
    parser.add_argument("--staged", action="store_true")
    options = parser.parse_args(argv)
    slow = options.slow or (options.staged and store_is_staged())
    # 大きいファイルほど時間がかかりやすいので、先に始める
    files = sorted((ROOT / "tests").glob("test_*.py"), key=lambda p: -p.stat().st_size)
    marks = ["slow"] if slow else []
    jobs = [(path, mark) for mark in [*marks, "not slow and not ollama"] for path in files]
    if not jobs:
        print("テストがありません")
        return 1
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(run, jobs))
    failed, skipped = results.count(False), results.count(None)
    print(f"{len(results)} 組のうち、失敗 {failed} 組、対象なし {skipped} 組")
    # 1 件も流していないのに、通ったことにしない
    return 0 if True in results and False not in results else 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.exit(main(sys.argv[1:]))
