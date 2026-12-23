"""個人情報の検査のテスト（検査のプログラムを直接呼ぶ）。

利用者名の入ったパスの例は、このファイル自体が検査に止められないように、実行時に組み立てる。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import personal_info
import pytest
from conftest import NOREPLY, Repo

Check = Callable[..., tuple[int, str]]

# 見つけても表示してはいけないもの（normalize した形）
HIDDEN = ("やまだ太郎", "yamada77", "xy-1234z", "someone")


@pytest.fixture
def check(repo: Repo, capsys: pytest.CaptureFixture[str]) -> Check:
    """検査を呼び、（終了コード, 表示）を返す。見つけた言葉を表示していないことも毎回確かめる。"""

    def run(*argv: str) -> tuple[int, str]:
        code = personal_info.main(list(argv))
        out = capsys.readouterr().out
        assert not [word for word in HIDDEN if word in personal_info.normalize(out)]
        return code, out

    return run


def user_path(name: str, drive: str = "C:", sep: str = "\\") -> str:
    return f"{drive}{sep}Users{sep}{name}"


# ---- コミットするファイル ----


def test_clean_files_pass(repo: Repo, check: Check) -> None:
    repo.add({"README.md": "こんにちは\n", "src/a.py": "x = 1\n"})
    code, out = check("staged")
    assert code == 0
    assert "問題は見つかりませんでした（ファイルの中身 2 件" in out


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("私はやまだ太郎です", 2),
        ("yamada77", 3),
        ("YAMADA77", 3),
        ("ｙａｍａｄａ７７", 3),
        ("型番はxy-1234zです", 4),
    ],
)
def test_personal_word_in_content(repo: Repo, check: Check, text: str, number: int) -> None:
    """大文字と小文字、全角と半角が違っても見つけ、場所と一覧の行番号だけを示す。"""
    repo.add({"docs/a.md": f"1 行目\n{text}\n"})
    code, out = check("staged")
    assert code == 1
    assert f"- docs/a.md:2：個人の言葉（一覧の {number} 行目）" in out


def test_personal_word_in_file_name(repo: Repo, check: Check) -> None:
    """ファイル名に入っているときは、表示するファイル名の中の言葉も伏せる。"""
    repo.add({"docs/YAMADA77-note.md": "XY-1234Z"})
    code, out = check("staged")
    assert code == 1
    assert "- docs/********-note.md（ファイル名）：個人の言葉（一覧の 3 行目）" in out
    assert "- docs/********-note.md:1：個人の言葉（一覧の 4 行目）" in out


def test_checks_what_will_be_committed(repo: Repo, check: Check) -> None:
    """git add した後に手元だけを直しても、コミットされるのは add した中身なので止める。"""
    repo.add({"a.txt": "yamada77"})
    (repo.path / "a.txt").write_text("直した", encoding="utf-8")
    assert check("staged")[0] == 1

    repo.git("add", "-A")
    (repo.path / "a.txt").write_text("yamada77", encoding="utf-8")
    assert check("staged")[0] == 0


def test_unchanged_files_are_checked_too(repo: Repo, check: Check) -> None:
    """一覧に言葉を足したら、前からあるファイルに入っているものも次のコミットで見つける。"""
    repo.commit({"old.txt": "あとから一覧に足す言葉"})
    repo.add({"new.txt": "関係のない変更"})
    assert check("staged")[0] == 0
    repo.words.write_text("あとから一覧に足す言葉\n", encoding="utf-8")
    code, out = check("staged")
    assert code == 1
    assert "old.txt:1" in out


# ---- 作成者 ----


@pytest.mark.parametrize(
    "email",
    [
        "someone@example.com",
        "someone@users.noreply.github.com.example.com",
        "someone@example.com@users.noreply.github.com",
    ],
)
def test_author_address_must_be_noreply(repo: Repo, check: Check, email: str) -> None:
    repo.git("config", "user.email", email)
    code, out = check("staged")
    assert code == 1
    assert "- 作成者：noreply でないメールアドレス" in out


@pytest.mark.parametrize("email", [NOREPLY, "octo@users.noreply.github.com"])
def test_noreply_address_passes(repo: Repo, check: Check, email: str) -> None:
    repo.git("config", "user.email", email)
    assert check("staged")[0] == 0


def test_committer_address_must_be_noreply(
    repo: Repo, check: Check, monkeypatch: pytest.MonkeyPatch
) -> None:
    """作成者が正しくても、コミットした人のアドレスが違えば止める。"""
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "someone@example.com")
    code, out = check("staged")
    assert code == 1
    assert "noreply でないメールアドレス" in out


def test_address_used_by_github_passes(repo: Repo, check: Check) -> None:
    """GitHub の画面でマージすると、コミットした人が noreply@github.com になる。"""
    repo.git("config", "user.email", "noreply@github.com")
    assert check("staged")[0] == 0


def test_personal_word_in_author_name(repo: Repo, check: Check) -> None:
    repo.git("config", "user.name", "やまだ太郎")
    code, out = check("staged")
    assert code == 1
    assert "- 作成者：個人の言葉（一覧の 2 行目）" in out


# ---- Windows のパス ----


@pytest.mark.parametrize(
    "text",
    [
        user_path("taro"),
        user_path("太郎", drive="d:"),
        user_path("taro", sep="\\\\"),  # JSON の中の書き方
        user_path("taro", sep="/"),
        user_path("taro", drive="/c", sep="/"),  # Git Bash の書き方
        user_path("taro", sep="¥"),
        user_path("taro").lower(),
    ],
)
def test_windows_path_with_user_name(repo: Repo, check: Check, text: str) -> None:
    repo.add({"a.txt": f"設定は {text}\\.claude にある"})
    code, out = check("staged")
    assert code == 1
    assert "- a.txt:1：利用者名の入った Windows のパス" in out


@pytest.mark.parametrize(
    "text",
    [
        user_path("<名前>"),
        user_path("%USERNAME%"),
        "%USERPROFILE%\\.claude.json",
        "https://api.github.com/users/octo",
        "D:\\work\\users.txt",
    ],
)
def test_path_without_user_name_passes(repo: Repo, check: Check, text: str) -> None:
    repo.add({"a.txt": text})
    assert check("staged")[0] == 0


# ---- 文字コード ----


@pytest.mark.parametrize(
    ("data", "place"),
    [
        ("1 行目\nやまだ太郎".encode("utf-8-sig"), "a.txt:2"),
        ("1 行目\nやまだ太郎".encode("utf-16"), "a.txt:2"),
        ("1 行目\nやまだ太郎".encode("utf-32"), "a.txt:2"),
        ("1 行目\nやまだ太郎".encode("iso2022_jp"), "a.txt:2"),
        ("1 行目\nやまだ太郎".encode("euc_jp"), "a.txt"),
        ("1 行目\nやまだ太郎".encode("cp932"), "a.txt"),
        (b"\x89PNG\0\0" + "やまだ太郎".encode(), "a.txt"),
        (b"\x89PNG\0\0" + "やまだ太郎".encode("utf-16-le"), "a.txt"),
    ],
)
def test_finds_words_in_other_encodings(
    repo: Repo, check: Check, data: bytes, place: str
) -> None:
    repo.add({"a.txt": data})
    code, out = check("staged")
    assert code == 1
    assert f"- {place}：個人の言葉（一覧の 2 行目）" in out


def test_says_when_a_file_cannot_be_read_as_text(repo: Repo, check: Check) -> None:
    """画像などは止めないが、確かめきれていないことを知らせる。"""
    repo.add({"image.png": b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"})
    code, out = check("staged")
    assert code == 0
    assert "注意：image.png は文字として読みきれません" in out


# ---- コミットの説明文 ----


def test_personal_word_in_message(repo: Repo, check: Check, tmp_path: Path) -> None:
    message = tmp_path / "message"
    message.write_text("件名\n\nyamada77 のために直した\n", encoding="utf-8")
    code, out = check("message", str(message))
    assert code == 1
    assert "- コミットの説明文 3 行目：個人の言葉（一覧の 3 行目）" in out


def test_word_in_line_added_by_git_is_explained(
    repo: Repo, check: Check, tmp_path: Path
) -> None:
    """未追跡のファイル名など、git が付けた行で止まったときは、そうと分かるようにする。"""
    message = tmp_path / "message"
    message.write_text("件名\n#\tyamada77.txt\n", encoding="utf-8")
    code, out = check("message", str(message))
    assert code == 1
    assert "2 行目（git が付けた説明の行かもしれません）：個人の言葉" in out


@pytest.mark.parametrize("encoding", ["cp932", "euc_jp", "iso2022_jp"])
def test_message_in_other_encodings(
    repo: Repo, check: Check, tmp_path: Path, encoding: str
) -> None:
    message = tmp_path / "message"
    message.write_bytes("やまだ太郎のため".encode(encoding))
    assert check("message", str(message))[0] == 1
    message.write_bytes("検査を直した".encode(encoding))
    code, out = check("message", str(message))
    assert code == 0
    assert ("注意：コミットの説明文" in out) == (encoding != "iso2022_jp")


def test_message_without_personal_info_passes(repo: Repo, check: Check, tmp_path: Path) -> None:
    """git commit -v が下に付ける差分はコミットに残らないので、調べない。"""
    message = tmp_path / "message"
    scissors = f"# {'-' * 24} >8 {'-' * 24}"
    message.write_text(f"件名\n{scissors}\n-yamada77\n", encoding="utf-8")
    assert check("message", str(message))[0] == 0


# ---- 個人の言葉の一覧 ----


def test_without_list_only_word_check_is_skipped(repo: Repo, check: Check) -> None:
    repo.git("config", "--unset", "personalinfo.words")
    repo.add({"a.txt": "中身"})
    code, out = check("staged")
    assert code == 0
    assert "一覧が設定されていないので、その検査だけ飛ばしました" in out

    repo.add({"a.txt": user_path("taro")})
    code, out = check("staged")
    assert code == 1
    assert "その検査だけ飛ばしました" in out
    assert "利用者名の入った Windows のパス" in out

    repo.git("config", "user.email", "someone@example.com")
    assert "noreply でないメールアドレス" in check("staged")[1]


@pytest.mark.parametrize(
    "content",
    [None, "# 説明だけ\n!公開してよい言葉\n".encode(), "やまだ".encode("cp932")],
)
def test_broken_list_stops(repo: Repo, check: Check, content: bytes | None) -> None:
    """一覧の場所を指したのに、ない・言葉がない・読めないときは、守りが外れているので止める。"""
    repo.words.unlink()
    if content is not None:
        repo.words.write_bytes(content)
    code, out = check("staged")
    assert code == 2
    assert "検査できないので止めました" in out


@pytest.mark.parametrize("line", ["yamada77#説明", "やまだ太郎＃説明"])
def test_description_without_space_stops(repo: Repo, check: Check, line: str) -> None:
    """# の前に空白がないと、説明まで 1 つの言葉になって守れないので、行を示して止める。"""
    repo.words.write_text(f"XY-1234Z\n{line}\n", encoding="utf-8")
    code, out = check("staged")
    assert code == 2
    assert "一覧の 2 行目は、# の前に空白を入れてください" in out


def test_list_with_bom_and_number_of_words(repo: Repo, check: Check) -> None:
    """メモ帳の「BOM 付き」で保存しても 1 行目を読め、読んだ言葉の数を表示する。"""
    repo.words.write_bytes("yamada77\nやまだ太郎 # 説明\n!octo\n".encode("utf-8-sig"))
    assert "一覧の言葉は 2 語" in check("staged")[1]
    repo.add({"a.txt": "yamada77"})
    assert check("staged")[0] == 1


def test_list_inside_the_repository_is_caught(repo: Repo, check: Check) -> None:
    """一覧を誤ってこのリポジトリに入れても、一覧の言葉そのものが見つかって止まる。"""
    repo.add({"words.txt": repo.words.read_bytes()})
    assert check("staged")[0] == 1


def test_public_words_pass(repo: Repo, check: Check) -> None:
    """公開してよい言葉の一部なら止めない。同じ言葉がほかの所にあれば止める。"""
    repo.git("config", "user.email", "9+yamada77-dev@users.noreply.github.com")
    repo.add({"README.md": "https://github.com/yamada77-dev/ai-memory"})
    assert check("staged")[0] == 0

    repo.add({"README.md": "https://github.com/yamada77-dev/ と yamada77"})
    assert check("staged")[0] == 1


def test_personal_word_longer_than_public_word(repo: Repo, check: Check) -> None:
    """公開してよい言葉を含む、もっと長い個人の言葉（メールアドレスなど）は止める。"""
    repo.words.write_text("yamada77-dev@example.com\n!yamada77-dev\n", encoding="utf-8")
    repo.add({"a.txt": "連絡先は yamada77-dev@example.com"})
    assert check("staged")[0] == 1


# ---- 今のファイルと、すべてのコミット ----


def test_all_in_empty_repository(check: Check) -> None:
    code, out = check("all")
    assert code == 0
    assert "コミット 0 件" in out


def test_all_finds_what_was_removed_later(repo: Repo, check: Check) -> None:
    repo.commit({"a.txt": "yamada77"})
    repo.commit({"a.txt": "消した"})
    assert check("staged")[0] == 0
    code, out = check("all")
    assert code == 1
    first = repo.git("rev-list", "--reverse", "HEAD").split()[0]
    assert f"- コミット {first[:7]} の a.txt:1：個人の言葉（一覧の 3 行目）" in out
    assert "コミットも作り直してください" in out


def test_all_looks_at_every_branch_and_counts(repo: Repo, check: Check) -> None:
    repo.commit({"a.txt": "1"})
    repo.git("switch", "-q", "-c", "other")
    repo.commit({"b.txt": "2"})
    repo.git("switch", "-q", "main")
    code, out = check("all")
    assert code == 0
    assert "（ファイルの中身 2 件、コミット 2 件）" in out

    repo.git("switch", "-q", "other")
    repo.commit({"b.txt": "yamada77"})
    repo.git("switch", "-q", "main")
    assert check("all")[0] == 1


def test_all_looks_at_names_and_tags(repo: Repo, check: Check) -> None:
    repo.commit({"a.txt": "1"})
    repo.git("branch", "yamada77-fix")
    assert "ブランチかタグの名前：個人の言葉" in check("all")[1]
    repo.git("branch", "-D", "yamada77-fix")
    assert check("all")[0] == 0
    repo.git("tag", "-a", "v1", "-m", "yamada77 の版")
    assert "の説明文 1 行目：個人の言葉" in check("all")[1]


@pytest.mark.parametrize("target", ["HEAD:a.txt", "HEAD^{tree}"])
@pytest.mark.parametrize("options", [[], ["-a", "-m", "メモ"]])
def test_tag_not_pointing_to_a_commit_stops(
    repo: Repo, check: Check, target: str, options: list[str]
) -> None:
    """ファイルやフォルダを直接指すタグは、コミットをたどっても中身を調べられないので止める。"""
    repo.commit({"a.txt": "1"})
    repo.git("tag", *options, "memo", target)
    code, out = check("all")
    assert code == 2
    assert "直接指すタグ" in out


def test_many_tags(repo: Repo, check: Check) -> None:
    """タグが多くても、コマンドの長さの上限を超えない。"""
    repo.commit({"a.txt": "1"})
    sha = repo.git("rev-parse", "HEAD")
    packed = "".join(f"{sha} refs/tags/v{n:04}\n" for n in range(1500))
    (repo.path / ".git" / "packed-refs").write_text(packed, encoding="utf-8", newline="\n")
    code, out = check("all")
    assert code == 0
    assert "コミット 1 件" in out


def test_replaced_commit_is_still_checked(repo: Repo, check: Check) -> None:
    """git replace で見えなくしても、元のコミットは送られるので調べる。"""
    repo.commit({"a.txt": "1"}, message="yamada77")
    old = repo.git("rev-parse", "HEAD")
    repo.git("commit", "-q", "--amend", "-m", "直した")
    new = repo.git("rev-parse", "HEAD")
    repo.git("update-ref", "refs/heads/main", old)
    repo.git("replace", old, new)
    assert check("all")[0] == 1


def test_submodule_name_is_checked(repo: Repo, check: Check) -> None:
    """サブモジュールは中身が手元になくても、名前を調べる。"""
    repo.commit({"a.txt": "1"})
    sha = repo.git("rev-parse", "HEAD")
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{sha},lib")
    assert check("staged")[0] == 0
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{sha},yamada77")
    assert check("staged")[0] == 1


def test_wrong_usage_stops(check: Check) -> None:
    assert check("unknown")[0] == 2
