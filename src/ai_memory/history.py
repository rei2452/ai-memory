"""記憶フォルダ専用の git による履歴。store からだけ呼ぶ。MCP には依存しない。

リモートは設定しない（PC の外に出さない）。呼び出し側（store）が記憶フォルダのロックを
持っている間に呼ぶ前提で、git の操作どうしが重ならない。
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import subprocess  # noqa: S404 git コマンドを決まった引数で呼ぶだけ
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# 履歴に入れないもの。.lock はロック用、.vectors.json は作り直せる埋め込み、
# /index.md は記憶から毎回作り直す概要、.tmp-* は書き込み途中の一時ファイル。
# index.md に / を付けないと、名前が index の記憶（knowledge/index.md など）まで外れてしまう
GITIGNORE = ".lock\n.vectors.json\n/index.md\n.tmp-*\n"
INIT_MESSAGE = "init"
# 1 回の操作（保存・削除・元に戻す・一覧）で git にかけてよい時間の合計（秒）。git はふつう
# 1 回 0.1 秒前後。git が固まっても、ロックを待つほかのプロセス（store.LOCK_TIMEOUT = 30 秒）が
# 時間切れになる前にロックを手放し、相手の保存を失敗させないよう、十分短くする。
OPERATION_BUDGET = 10.0
# このリポジトリだけの設定。.git の中には書かず毎回渡すので、初期化が途中で止まっても欠けない。
# 署名やフックなど、利用者の全体設定に左右されないようにする
_CONFIG = (
    "user.name=ai-memory",
    "user.email=ai-memory@localhost",
    "commit.gpgsign=false",
    "core.autocrlf=false",
    "core.hooksPath=.git/no-hooks",
    "core.quotepath=false",
    # 利用者全体の gitignore（既定の ~/.config/git/ignore を含む）を読まない。そこに *.md などが
    # あると、記憶が履歴に入らず、しかもエラーにならないため
    "core.excludesFile=",
    # 利用者全体の attributes（既定の ~/.config/git/attributes）も読まない。改行の変換などで、
    # 記憶のファイルが書いたとおりに残らなくなるのを防ぐ
    "core.attributesFile=",
)
_SEP = "\x1f"  # git log の項目の区切り（件名に入らない文字）


class HistoryError(Exception):
    """git が使えない、または git の操作に失敗した。理由は利用者に見せてよい文にする。"""


@dataclass(frozen=True)
class Commit:
    """あるファイルを変えた 1 つのコミット。"""

    sha: str
    date: str  # 「2026-12-21 21:30:05」（PC の時刻）
    subject: str
    status: str  # A（追加）、M（変更）、D（削除）


def _git_exe() -> str:
    exe = shutil.which("git")
    if exe is None:
        raise HistoryError("git が見つかりません")
    return exe


def _clean_env() -> dict[str, str]:
    """git に渡す環境変数。GIT_ で始まるものを外し、利用者全体・システムの設定を読ませない。

    コミット前フックの中で動くと GIT_DIR や GIT_INDEX_FILE が設定されており、そのままだと
    コードのリポジトリを操作してしまうため。全体の設定（gitignore、フック、署名など）は、
    記憶が履歴に入るかどうかを左右しうるので使わない。
    """
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


class History:
    """記憶フォルダ root の git を扱う。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._deadline: float | None = None

    def start_operation(self, budget: float = OPERATION_BUDGET) -> None:
        """これから 1 回の操作を始める。以後の git の呼び出しは、合計 budget 秒で打ち切る。"""
        self._deadline = time.monotonic() + budget

    def _timeout(self) -> float:
        if self._deadline is None:
            return OPERATION_BUDGET
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise HistoryError("git の処理が時間内に終わりませんでした")
        return left

    # ---- git の呼び出し ----
    def _run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        exe = _git_exe()
        timeout = self._timeout()
        options = [f"safe.directory={self.root.as_posix()}", *_CONFIG]
        cmd = [exe, *(x for o in options for x in ("-c", o)), "-C", str(self.root), *args]
        # Claude Desktop のようにコンソールのないプロセスから呼んでも、黒い窓を出さない
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            proc = subprocess.run(  # noqa: S603 自分で組み立てた引数だけを渡す
                cmd,
                capture_output=True,
                env=_clean_env(),
                timeout=timeout,
                check=False,
                creationflags=flags,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise HistoryError(f"git を実行できません（{type(e).__name__}）") from e
        if check and proc.returncode != 0:
            message = proc.stderr.decode("utf-8", "replace").strip().splitlines()
            reason = message[-1] if message else f"終了コード {proc.returncode}"
            raise HistoryError(f"git {args[0]} に失敗しました: {reason}")
        return proc

    # ---- 初期化 ----
    def ensure_repo(self) -> None:
        """記憶フォルダに git がなければ作り、今の中身を最初のコミットにする。"""
        if (self.root / ".git").exists():
            self._remove_stale_index_lock()
            self._fix_old_gitignore()
            if self._run("rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0:
                return
            # init の後、最初のコミットの前に止まっていた。最初のコミットからやり直す
            self._commit_all(INIT_MESSAGE)
            return
        _git_exe()  # git がなければ、何も作らずに失敗する
        self._run("init", "-q")
        gitignore = self.root / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(GITIGNORE, encoding="utf-8", newline="\n")
        self._commit_all(INIT_MESSAGE)

    def _fix_old_gitignore(self) -> None:
        """前の版が作った .gitignore の index.md の行を /index.md に直す。ほかの行は変えない。

        読み取り専用などで直せなくても、履歴は使えるので続ける（次の操作でまた試す）。
        """
        path = self.root / ".gitignore"
        tmp = self.root / ".tmp-gitignore"
        with contextlib.suppress(OSError):
            old = path.read_bytes()
            new = re.sub(rb"(?m)^index\.md(?=\r?$)", b"/index.md", old)
            if new != old:
                try:
                    tmp.write_bytes(new)
                    os.replace(tmp, path)
                finally:
                    tmp.unlink(missing_ok=True)

    def _remove_stale_index_lock(self) -> None:
        """前回 git が途中で止まって残した index.lock を消す。

        git を呼ぶのは記憶フォルダのロックを持つ 1 プロセスだけなので、ロックの中で見つかった
        index.lock は残骸とみなせる。消さないと、以後のコミットがすべて失敗する。
        """
        (self.root / ".git" / "index.lock").unlink(missing_ok=True)

    # ---- 記録 ----
    def commit(self, message: str) -> None:
        """記憶フォルダの今の状態を 1 つのコミットにする（中身が変わらなくても 1 つ作る）。"""
        self.ensure_repo()
        self._commit_all(message)

    def _commit_all(self, message: str) -> None:
        self._run("add", "-A")
        self._run("commit", "-q", "--allow-empty", "--no-verify", "-m", message)

    # ---- 読み出し ----
    def log(self, rel_path: str) -> list[Commit]:
        """rel_path（記憶フォルダからの相対パス）を変えたコミットを、新しい順に返す。

        大文字小文字だけが違う名前（手で Hand.md に変えたなど）で記録された版も、同じ記憶として
        扱う。Windows では同じファイルを指すため。
        """
        self.ensure_repo()
        proc = self._run(
            "log",
            "--no-renames",
            f"--format={_SEP}%H{_SEP}%ad{_SEP}%s",
            "--date=format-local:%Y-%m-%d %H:%M:%S",
            "--name-status",
            "--",
            f":(icase){rel_path}",
        )
        commits: list[Commit] = []
        for chunk in proc.stdout.decode("utf-8", "replace").split(f"\n{_SEP}"):
            head, *rest = chunk.lstrip("\n").removeprefix(_SEP).split("\n")
            statuses = [x[:1] for x in rest if "\t" in x]
            if statuses:
                sha, when, subject = head.split(_SEP, 2)
                # 名前を変えたコミットには、前の名前の削除（D）と新しい名前の追加が並ぶ
                status = next((s for s in statuses if s != "D"), "D")
                commits.append(Commit(sha, when, subject, status))
        return commits

    def keep(self, rel_path: str, message: str) -> None:
        """rel_path の今の中身（手で書いた中身など）を履歴に残す。もう残っていれば何もしない。

        git status が「変更なし」と答えても、履歴に入っていないことがある（.gitignore で外れて
        いる、名前の大文字小文字だけを変えた、など）。そこで履歴の中身と今のファイルを直接
        比べ、コミットの後にも確かめる。残ったと確かめられなければ HistoryError。
        """
        self.ensure_repo()
        if self._is_kept(rel_path):
            return
        self.commit(message)
        if not self._is_kept(rel_path):
            raise HistoryError("コミットしても履歴に入りません（.gitignore で外れているなど）")

    def _is_kept(self, rel_path: str) -> bool:
        """最後のコミットの rel_path が、今のファイルと同じか（どちらにもなければ同じとみなす）。"""
        kept = self._blobs("HEAD", rel_path)  # 先頭が、show で取り出せるもの
        try:
            now = (self.root / rel_path).read_bytes()
        except FileNotFoundError:
            return not kept
        if not kept:
            return False
        blob = b"blob %d\0" % len(now) + now  # git が中身の番号を決める方法と同じ
        # 番号の形式はフォルダごとに違う（今の git は SHA-1、Git 3.0 からは SHA-256 が既定の予定）
        name = "sha256" if len(kept[0]) == 64 else "sha1"
        return hashlib.new(name, blob, usedforsecurity=False).hexdigest() == kept[0]

    def _blobs(self, sha: str, rel_path: str) -> list[str]:
        """コミット sha にある rel_path の中身の番号。名前の大文字小文字は区別しない（log と同じ）。

        大文字小文字だけが違う名前が並んでいるときは、rel_path と同じ名前のものを先にする。
        """
        listed = self._run("ls-tree", "-r", "-z", sha).stdout.decode("utf-8", "replace")
        rows = [row.split("\t", 1) for row in listed.split("\0") if row]
        found = [(name, info.split()[2]) for info, name in rows if name.lower() == rel_path.lower()]
        return [blob for _, blob in sorted(found, key=lambda f: f[0] != rel_path)]

    def show(self, sha: str, rel_path: str) -> bytes:
        """コミット sha の時点の rel_path の中身を返す。"""
        self.ensure_repo()
        blobs = self._blobs(sha, rel_path)
        if not blobs:
            raise HistoryError(f"この版に {rel_path} がありません")
        return self._run("cat-file", "blob", blobs[0]).stdout

    def remotes(self) -> list[str]:
        """設定されているリモートの名前（ふつうは空）。"""
        self.ensure_repo()
        return self._run("remote").stdout.decode("utf-8", "replace").split()
