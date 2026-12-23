"""git のフックのテスト（実際に git commit と git push を実行する）。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import HOOKS, NOREPLY, Repo

SOMEONE = "someone <someone@example.com>"


def stopped(done: subprocess.CompletedProcess[str], reason: str) -> bool:
    """検査が理由を示して止めたか。ほかの原因の失敗と区別する。"""
    found = "件見つかったので止めました" in done.stderr and reason in done.stderr
    return done.returncode != 0 and found


# ---- コミット ----


def test_commit_with_personal_word_is_stopped(repo: Repo) -> None:
    repo.add({"a.txt": "yamada77"})
    done = repo.run("commit", "-m", "変更", hooks=True)
    assert stopped(done, "a.txt:1：個人の言葉")
    assert "yamada77" not in done.stdout + done.stderr
    assert repo.run("rev-parse", "--verify", "-q", "HEAD").returncode != 0  # コミットはできていない


def test_commit_by_other_address_is_stopped(repo: Repo) -> None:
    """設定が正しくても、--author で違うアドレスを付けたら止める。"""
    repo.add({"a.txt": "中身"})
    done = repo.run("commit", "-m", "変更", f"--author={SOMEONE}", hooks=True)
    assert stopped(done, "作成者：noreply でないメールアドレス")


def test_commit_message_with_personal_word_is_stopped(repo: Repo, tmp_path: Path) -> None:
    message = tmp_path / "message"
    message.write_text("yamada77 のため\n", encoding="utf-8")
    done = repo.run("hook", "run", "commit-msg", "--", str(message), hooks=True)
    assert stopped(done, "コミットの説明文 1 行目：個人の言葉")
    message.write_text("検査を足した\n", encoding="utf-8")
    assert repo.run("hook", "run", "commit-msg", "--", str(message), hooks=True).returncode == 0


def test_merge_is_checked(repo: Repo) -> None:
    repo.commit({"a.txt": "1"})
    repo.git("switch", "-q", "-c", "other")
    repo.commit({"b.txt": "yamada77"})
    repo.git("switch", "-q", "main")
    done = repo.run("merge", "--no-ff", "-m", "マージ", "other", hooks=True)
    assert stopped(done, "b.txt:1：個人の言葉")


# ---- 有効にする ----


def install(repo: Repo) -> subprocess.CompletedProcess[str]:
    """このリポジトリのフックを写して有効にする（core.hooksPath を使わないときの動き）。"""
    if not (repo.path / ".githooks").exists():
        shutil.copytree(HOOKS, repo.path / ".githooks")
    return repo.run("-c", "alias.setup=!sh .githooks/install", "setup", plain=True)


def test_install_puts_hooks_that_stop_without_githooks(repo: Repo) -> None:
    """.githooks のないブランチでも、黙って飛ばさずに止める。"""
    repo.git("config", "core.hooksPath", ".githooks")
    done = install(repo)
    assert done.returncode == 0, done.stderr
    assert repo.run("config", "--local", "core.hooksPath", plain=True).stdout == ""
    assert install(repo).returncode == 0  # もう一度実行しても同じ
    folder = repo.path / ".git" / "hooks"
    for name in ("pre-commit", "pre-merge-commit", "commit-msg", "pre-push"):
        assert f".githooks/{name}" in (folder / name).read_text(encoding="utf-8")
    repo.add({"a.txt": "1"})
    done = repo.run("commit", "-m", "変更", plain=True)
    assert "に .venv がありません" in done.stderr  # .githooks の検査まで届いている
    assert done.returncode != 0

    repo.commit({})
    repo.push("main", hooks=False)
    repo.git("switch", "-q", "--orphan", "pages")
    shutil.rmtree(repo.path / ".githooks", ignore_errors=True)
    repo.add({"b.txt": "2"})
    done = repo.run("commit", "-m", "変更", plain=True)
    assert done.returncode != 0
    assert ".githooks/pre-commit がありません" in done.stderr
    repo.git("commit", "-q", "-m", "変更")
    done = repo.run("push", "origin", "pages", plain=True)
    assert done.returncode != 0
    assert ".githooks/pre-push がありません" in done.stderr


def test_install_keeps_other_hooks(repo: Repo) -> None:
    """ほかのフックがあれば、上書きせずに止める。"""
    other = repo.path / ".git" / "hooks" / "pre-push"
    other.parent.mkdir(exist_ok=True)
    other.write_text("#!/bin/sh\n", encoding="utf-8")
    repo.git("config", "core.hooksPath", ".githooks")
    done = install(repo)
    assert done.returncode != 0
    assert other.read_text(encoding="utf-8") == "#!/bin/sh\n"
    assert not (other.parent / "pre-commit").exists()
    kept = repo.run("config", "--local", "core.hooksPath", plain=True).stdout.strip()
    assert kept == ".githooks"  # 前の設定の守りを外さない


# ---- 送信 ----


def test_clean_push_passes(repo: Repo) -> None:
    repo.commit({"a.txt": "中身"})
    done = repo.push("main")
    assert done.returncode == 0, done.stderr
    assert repo.git("ls-remote", "origin", "main")


def test_push_is_stopped_by_removed_content(repo: Repo) -> None:
    """後のコミットで消しても、前のコミットから見えるので送らない。"""
    repo.commit({"a.txt": "yamada77"})
    repo.commit({"a.txt": "消した"})
    assert stopped(repo.push("main"), "の a.txt:1：個人の言葉")
    assert not repo.git("ls-remote", "origin")


@pytest.mark.parametrize(
    ("options", "message", "reason"),
    [
        ([], "yamada77 のため", "の説明文 1 行目：個人の言葉"),
        ([f"--author={SOMEONE}"], "変更", "の作成者：noreply でないメールアドレス"),
    ],
)
def test_push_is_stopped_by_commit(
    repo: Repo, options: list[str], message: str, reason: str
) -> None:
    repo.commit({"a.txt": "中身"}, *options, message=message)
    assert stopped(repo.push("main"), reason)


def test_push_is_stopped_by_merge(repo: Repo) -> None:
    """マージのときにだけ書き足した中身も見つける。"""
    repo.commit({"a.txt": "1"})
    repo.git("switch", "-q", "-c", "other")
    repo.commit({"b.txt": "2"})
    repo.git("switch", "-q", "main")
    repo.commit({"c.txt": "3"})
    repo.git("merge", "-q", "--no-commit", "other")
    repo.commit({"b.txt": "yamada77"}, message="マージ")
    assert len(repo.git("rev-list", "--parents", "-1", "HEAD").split()) == 3
    assert stopped(repo.push("main"), "の b.txt:1：個人の言葉")


def test_push_is_stopped_by_tag(repo: Repo) -> None:
    """コミットに問題がなくても、タグの説明文と作成者を調べる。"""
    repo.commit({"a.txt": "中身"})
    repo.git("tag", "-a", "v1", "-m", "yamada77 の版")
    assert stopped(repo.push("v1"), "の説明文 1 行目：個人の言葉")
    repo.git("-c", "user.email=someone@example.com", "tag", "-a", "v2", "-m", "版")
    assert stopped(repo.push("v2"), "の作成者：noreply でないメールアドレス")
    repo.git("tag", "-a", "v3", "-m", "版")
    assert repo.push("v3").returncode == 0


def test_push_looks_inside_tags(repo: Repo) -> None:
    """タグの中に書かれた名前と、タグを指すタグの先も調べる。"""
    repo.commit({"a.txt": "中身"})
    repo.git("tag", "-a", "yamada77", "-m", "版")
    assert stopped(repo.push("yamada77:refs/tags/v1"), "の見出し：個人の言葉")
    repo.git("tag", "-a", "inner", "-m", "yamada77 の版")
    repo.git("tag", "-a", "outer", "-m", "版", "inner")
    assert stopped(repo.push("outer"), "の説明文 1 行目：個人の言葉")


def test_push_is_stopped_by_tag_of_a_file(repo: Repo) -> None:
    repo.commit({"a.txt": "yamada77"})
    repo.git("tag", "memo", "HEAD:a.txt")
    done = repo.push("memo")
    assert done.returncode != 0
    assert "直接指すタグ" in done.stderr


def test_push_is_stopped_by_committer(repo: Repo) -> None:
    repo.add({"a.txt": "中身"})
    author = f"--author=octo <{NOREPLY}>"
    repo.git("-c", "user.email=someone@example.com", "commit", "-q", "-m", "変更", author)
    assert stopped(repo.push("main"), "の作成者：noreply でないメールアドレス")


def test_push_of_a_revision_with_spaces(repo: Repo) -> None:
    repo.commit({"a.txt": "yamada77"})
    done = repo.push("main@{1 second ago}:refs/heads/x")
    assert stopped(done, "a.txt:1：個人の言葉")


def test_push_is_stopped_by_branch_name(repo: Repo) -> None:
    repo.commit({"a.txt": "中身"})
    done = repo.push("main:yamada77-fix")
    assert stopped(done, "送り先のブランチかタグの名前：個人の言葉")


def test_push_checks_only_what_is_new(repo: Repo) -> None:
    """送信済みのコミットは調べ直さない（ほかの人が書いたコミットで、ずっと止まらないように）。"""
    repo.commit({"a.txt": "中身"}, f"--author={SOMEONE}")
    assert repo.push("main", hooks=False).returncode == 0
    repo.commit({"a.txt": "次の変更"})
    done = repo.push("main")
    assert done.returncode == 0, done.stderr
    assert "コミット 1 件" in done.stderr


@pytest.mark.parametrize("change", ["作り直す", "URL を変える", "pushurl を足す"])
def test_push_to_another_place_checks_everything(repo: Repo, change: str) -> None:
    """前の送り先に送ったコミットでも、今の送り先になければ調べる。"""
    repo.commit({"a.txt": "yamada77"})
    assert repo.push("main", hooks=False).returncode == 0
    place = repo.remote
    if change == "作り直す":
        repo.remote.rename(repo.remote.with_name("old.git"))
    else:
        place = repo.remote.with_name("other.git")
        push_only = ["--push"] if change == "pushurl を足す" else []
        repo.git("remote", "set-url", *push_only, "origin", str(place))
    repo.git("init", "-q", "--bare", "-b", "main", str(place))
    assert stopped(repo.push("main"), "の a.txt:1：個人の言葉")
    assert not repo.git("ls-remote", str(place))


def test_deleting_a_branch_passes(repo: Repo) -> None:
    repo.commit({"a.txt": "中身"})
    assert repo.push("main", "main:old", hooks=False).returncode == 0
    done = repo.push(":old")
    assert done.returncode == 0, done.stderr
