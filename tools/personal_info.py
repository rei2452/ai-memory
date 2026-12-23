"""個人情報が公開リポジトリに入るのを止める検査。git のフックから呼ぶ。標準ライブラリだけを使う。

使い方（終了コード：0＝問題なし、1＝見つかった、2＝検査できない。0 以外ならコミットや送信が止まる）
    personal_info.py staged             これからコミットするファイルと作成者（pre-commit から）
    personal_info.py message <ファイル>   コミットの説明文（commit-msg から）
    personal_info.py push <送り先の URL>  これから送るコミットとタグ（pre-push から）
    personal_info.py all                今のファイルと、すべてのコミットとタグ（手で確かめるとき）

見つけるもの
    1. 個人の言葉。一覧はそれ自体が個人情報なので、このリポジトリの外に置き、場所を次で指す。
           git config personalinfo.words <一覧のファイル>
       一覧は UTF-8 で 1 行に 1 語。「!」で始まる行は公開してよい言葉。「#」から後ろは説明
       （言葉の後ろに書くときは、# の前に空白を入れる）。
       場所を指していない PC では、この検査だけを飛ばし、飛ばしたと表示する。
       場所を指したのに読めないときは、守りが外れたまま進まないように止める。
    2. 作成者のメールアドレスのうち、GitHub の非公開用のアドレス（noreply）でないもの。
    3. 利用者名の入った Windows のパス（C:\\Users\\<名前>）。例として書いた <名前> は許す。

見つけたときは場所と種類だけを表示し、見つけた言葉そのものは表示しない。

見つけられないもの
    行をまたぐ言葉、符号化された言葉（base64、URL エンコードなど）、画像に写った文字。

コミットのときに調べず、送信のときに初めて止まるもの
    cherry-pick、rebase、am で作ったコミット。説明文の切り取り線（>8）より下に書いたもの。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_KEY = "personalinfo.words"
LABEL = "[個人情報の検査]"

# noreply@github.com は、GitHub の画面で操作したときに GitHub が付けるアドレス
_NOREPLY = re.compile(r"[^@\s]+@users\.noreply\.github\.com|noreply@github\.com", re.IGNORECASE)
# 「C:\Users\」の直後が文字か数字なら、利用者名とみなす（<名前> や %USERNAME% は当たらない）。
# C:/Users/、/c/Users/、JSON の C:\\Users\\ も同じに扱う。normalize した文字列に使う
_USER_PATH = re.compile(r"(?:[a-z]:|/[a-z])[\\/¥]+users[\\/¥]+\w")
_PERSON = re.compile(r" ?(?:author|committer|tagger) (.*)")
# git commit -v が説明文の下に付ける差分の始まり。ここから下はコミットに残らない
_SCISSORS = re.compile(rb"^\S+ -{24} >8 -{24}\r?$", re.MULTILINE)


class CheckError(Exception):
    """検査できないときのエラー。見逃すより安全なので、コミットや送信を止める。"""


def normalize(text: str) -> str:
    """表記の違い（全角と半角、大文字と小文字）をそろえる。"""
    return unicodedata.normalize("NFKC", text).casefold()


def decode(data: bytes) -> tuple[list[str], bool]:
    """中身を文字にする。（読み方の候補, 確実に読めたか）を返す。

    UTF-8（または目印の付いた UTF-16、UTF-32）で読めないときは、ありそうな読み方をすべて返す。
    """
    try:
        if data[:4] in (b"\xff\xfe\0\0", b"\0\0\xfe\xff"):  # 始まりが UTF-16 と同じなので先に見る
            return [data.decode("utf-32")], True
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return [data.decode("utf-16")], True
        if b"\0" not in data:
            texts = [data.decode("utf-8")]
            if b"\x1b$" in data:  # ISO-2022-JP は UTF-8 としても読めてしまう
                texts.append(data.decode("iso2022_jp", "replace"))
            return texts, True
    except UnicodeDecodeError:
        pass
    guesses = ("utf-8", "cp932", "euc_jp", "utf-16-le", "utf-16-be")
    return [data.decode(e, "replace") for e in guesses], False


# ---- 個人の言葉の一覧 ----


def _spans(word: str, text: str) -> list[tuple[int, int]]:
    """text の中で word が出てくる場所（始まり, 終わり）。重なっているものも数える。"""
    if word not in text:
        return []
    return [(m.start(), m.start() + len(word)) for m in re.finditer(f"(?={re.escape(word)})", text)]


@dataclass(frozen=True)
class Words:
    """個人の言葉の一覧。言葉は normalize してある。"""

    personal: tuple[tuple[int, str], ...] = ()  # （一覧の行番号, 言葉）
    public: tuple[str, ...] = ()  # 公開してよい言葉

    def find(self, text: str) -> list[tuple[int, int, int]]:
        """normalize した文字列から個人の言葉を探し、（一覧の行番号, 始まり, 終わり）を返す。

        公開してよい言葉の一部として出てきたものは数えない。
        """
        allowed = [span for word in self.public for span in _spans(word, text)]
        return [
            (number, start, end)
            for number, word in self.personal
            for start, end in _spans(word, text)
            if not any(a <= start and end <= b for a, b in allowed)
        ]


def load_words() -> Words | None:
    """一覧を読む。場所が設定されていなければ None を返す。"""
    place = git("config", "--type=path", "--default=", "--get", CONFIG_KEY).decode("utf-8").strip()
    if not place:
        return None
    try:
        lines = Path(place).read_bytes().decode("utf-8-sig").split("\n")
    except (OSError, UnicodeDecodeError) as e:
        raise CheckError(
            "個人の言葉の一覧を読めません。"
            f"場所（git config {CONFIG_KEY}）と、UTF-8 で保存されているかを確かめてください"
        ) from e
    personal, public = [], []
    for number, line in enumerate(lines, 1):
        word = re.split(r"(?:^|\s)#", normalize(line))[0].strip()
        if "#" in word:  # 説明まで 1 つの言葉とみなすと、その言葉を守れない
            raise CheckError(f"個人の言葉の一覧の {number} 行目は、# の前に空白を入れてください")
        if word.startswith("!"):
            public.append(word[1:].strip())
        elif word:
            personal.append((number, word))
    if not personal:
        raise CheckError("個人の言葉の一覧に、言葉が 1 つもありません")
    return Words(tuple(personal), tuple(filter(None, public)))


# ---- git から読む ----


def git(*args: str, stdin: bytes = b"", check: bool = True) -> bytes:
    exe = shutil.which("git")
    if exe is None:
        raise CheckError("git が見つかりません")
    # 差し替え（git replace）で見えなくなっている元の中身も送られるので、差し替えは使わない
    cmd = [exe, "--no-replace-objects", *args]
    proc = subprocess.run(cmd, input=stdin, stdout=subprocess.PIPE, check=False)  # noqa: S603
    if check and proc.returncode != 0:
        raise CheckError(f"git {args[0]} に失敗しました")
    return proc.stdout


def read_objects(shas: Iterable[str]) -> Iterator[tuple[str, bytes]]:
    """コミットやファイルの中身をまとめて読み、（sha, 中身）を順に返す。"""
    data = git("cat-file", "--batch", stdin="".join(f"{s}\n" for s in shas).encode())
    pos = 0
    while pos < len(data):
        start = data.index(b"\n", pos) + 1
        header = data[pos:start].split()
        if len(header) != 3:  # 「<sha> missing」
            raise CheckError("git の中に読めないものがあります")
        end = start + int(header[2])
        yield header[0].decode(), data[start:end]
        pos = end + 1


def parse_changes(raw: bytes) -> Iterator[tuple[str, str, str]]:
    """git の --raw -z の出力から、足したか変えたファイルを（コミット, 中身の sha, 名前）で返す。

    コミットの出力でなければ、コミットは空文字。サブモジュールは中身がないので sha が空文字。
    """
    commit = ""
    tokens = iter(raw.split(b"\0"))
    for token in tokens:
        if not token.startswith(b":"):
            commit = token.decode().strip() or commit
            continue
        _, mode, _, sha, _ = token.split(b" ")
        path = next(tokens).decode("utf-8", "replace")
        if mode != b"000000":  # 消したファイルは、足したときのコミットで調べる
            yield commit, "" if mode == b"160000" else sha.decode(), path


# ---- 検査 ----


@dataclass
class Checker:
    """見つけたものをためる。場所と種類だけを持ち、見つけた言葉は持たない。"""

    words: Words
    found: dict[str, None] = field(default_factory=dict)  # 順番を保ったまま重複を除く
    unreadable: dict[str, None] = field(default_factory=dict)
    contents: set[str] = field(default_factory=set)  # 調べた中身の sha
    commits: int = 0

    def line(self, place: str, text: str) -> None:
        """1 行を調べる。place は表示する場所。"""
        text = normalize(text)
        for number, _, _ in self.words.find(text):
            self.found[f"{place}：個人の言葉（一覧の {number} 行目）"] = None
        if _USER_PATH.search(text):
            self.found[f"{place}：利用者名の入った Windows のパス（<名前> に書き換える）"] = None

    def person(self, place: str, value: str) -> None:
        """「名前 <アドレス> 日時」の形の作成者を調べる。"""
        name, _, rest = value.partition("<")
        address = rest.partition(">")[0]
        if not _NOREPLY.fullmatch(address):
            self.found[
                f"{place}：noreply でないメールアドレス"
                "（git config user.email に GitHub の noreply アドレスを設定する）"
            ] = None
        self.line(place, f"{name}<{address}>")

    def message(self, place: str, data: bytes, comment: str = "") -> None:
        """説明文を調べる。comment は、# で始まる行で見つけたときに添える言葉。"""
        texts, sure = decode(data)
        if not sure:
            self.unreadable[place] = None
        for text in texts:
            for number, line in enumerate(text.split("\n"), 1):
                note = comment if line.startswith("#") else ""
                self.line(f"{place} {number} 行目{note}", line)

    def git_object(self, place: str, raw: bytes) -> None:
        """コミットやタグの、作成者と説明文を調べる。"""
        head, _, body = raw.partition(b"\n\n")
        for text in decode(head)[0]:
            for line in text.split("\n"):
                if person := _PERSON.fullmatch(line):
                    self.person(f"{place} の作成者", person[1])
                elif line.split(" ")[0] not in ("tree", "parent", "object"):
                    self.line(f"{place} の見出し", line)
        self.message(f"{place} の説明文", body)

    def files(self, changes: Iterable[tuple[str, str, str]]) -> None:
        """ファイルの名前と中身を調べる。同じ名前と同じ中身は、最初の 1 回だけ調べる。"""
        names: set[str] = set()
        contents: dict[str, str] = {}
        for commit, sha, path in changes:
            place = (f"コミット {commit[:7]} の " if commit else "") + self.mask(path)
            if path not in names:
                names.add(path)
                self.line(f"{place}（ファイル名）", path)
            if sha:
                contents.setdefault(sha, place)
        for sha, data in read_objects(contents):
            self.contents.add(sha)
            self.content(contents[sha], data)

    def content(self, place: str, data: bytes) -> None:
        texts, sure = decode(data)
        if not sure:
            self.unreadable[place] = None
        for text in texts:
            for number, line in enumerate(text.split("\n"), 1):
                self.line(f"{place}:{number}" if sure else place, line)

    def mask(self, path: str) -> str:
        """表示するファイル名。個人の言葉が入っていれば、その部分を伏せる。"""
        text = normalize(path)
        hidden = {i for _, start, end in self.words.find(text) for i in range(start, end)}
        if not hidden:
            return path
        return "".join("*" if i in hidden else ch for i, ch in enumerate(text))


def check_staged(checker: Checker) -> None:
    """これからコミットする中身を、変えていないファイルも含めて調べる。"""
    for name in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        checker.person("作成者", git("var", name).decode("utf-8", "replace"))
    nothing = git("hash-object", "-t", "tree", "--stdin").decode().strip()
    raw = git("diff-index", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev", nothing)
    checker.files(parse_changes(raw))


def types_of(shas: Iterable[str]) -> dict[str, str]:
    """git の中のものの種類（commit、tag など）をまとめて調べる。手元にないものは missing。"""
    stdin = "".join(f"{s}\n" for s in shas).encode()
    lines = git("cat-file", "--batch-check=%(objectname) %(objecttype)", stdin=stdin).decode()
    return {sha: kind for sha, kind in (line.split(" ") for line in lines.splitlines())}


def check_tags(checker: Checker, shas: Iterable[str]) -> None:
    """説明文の付いたタグを調べる。タグを指すタグもたどる。コミットは check_commits で調べる。"""
    pending = list(shas)
    while pending:
        types = types_of(pending)
        if set(types.values()) - {"commit", "tag"}:
            raise CheckError("コミットではなく、ファイルやフォルダを直接指すタグがあります")
        tags = [sha for sha, kind in types.items() if kind == "tag"]
        pending = []
        for sha, raw in read_objects(tags):
            checker.git_object(f"タグ {sha[:7]}", raw)
            pending.append(raw.split(maxsplit=2)[1].decode())  # 1 行目は「object <sha>」


def check_commits(checker: Checker, tips: Iterable[str], sent: Iterable[str] = ()) -> None:
    """tips からたどれるコミットを古い順に調べる。sent からたどれるものは除く。

    後のコミットで消した中身も履歴に残るので、すべて見る。
    """
    revisions = "".join(f"{s}\n" for s in [*tips, *(f"^{s}" for s in sent)]).encode()
    commits = git("rev-list", "--reverse", "--stdin", stdin=revisions).decode().split()
    checker.commits += len(commits)
    for sha, raw in read_objects(commits):
        checker.git_object(f"コミット {sha[:7]}", raw)
    options = ("-r", "-m", "--root", "--raw", "-z", "--no-renames", "--no-abbrev")
    raw = git("diff-tree", "--stdin", *options, stdin="".join(f"{s}\n" for s in commits).encode())
    checker.files(parse_changes(raw))


def already_sent(url: str) -> list[str]:
    """送り先に今あるコミットのうち、手元にもあるもの。

    手元の控え（refs/remotes）は、送り先を作り直したり変えたりすると実際と食い違うので使わない。
    送り先に聞けなければ空を返し、すべてのコミットを調べる。
    """
    lines = git("ls-remote", "--", url, check=False).decode("utf-8", "replace").splitlines()
    types = types_of({line.split("\t")[0] for line in lines})
    return [sha for sha, kind in types.items() if kind == "commit"]


def check_push(checker: Checker, url: str, refs: str) -> None:
    """これから送るものを調べる。refs は git が pre-push に渡す一覧。送り先にあるコミットは除く。"""
    tips = []
    for line in refs.splitlines():
        _, sha, remote_name, _ = line.rsplit(" ", 3)  # 手元の側の名前には空白が入ることがある
        if sha.strip("0"):  # すべて 0 なら、送り先のブランチを消すだけ
            checker.line("送り先のブランチかタグの名前", remote_name)
            tips.append(sha)
    if tips:
        check_tags(checker, tips)
        check_commits(checker, tips, already_sent(url))


def check_all(checker: Checker) -> None:
    """今のファイルと、すべてのブランチとタグからたどれるコミットを調べる。"""
    check_staged(checker)
    tips = git("rev-parse", "--verify", "-q", "HEAD", check=False).decode().split()
    refs = git("for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/tags")
    for line in refs.decode("utf-8", "replace").splitlines():
        sha, name = line.split(" ", 1)
        checker.line("ブランチかタグの名前", name)
        tips.append(sha)
    check_tags(checker, tips)
    if tips:
        check_commits(checker, tips)


def main(argv: list[str]) -> int:
    try:
        words = load_words()
        checker = Checker(words or Words())
        match argv:
            case ["staged"]:
                check_staged(checker)
            case ["message", path]:
                text = _SCISSORS.split(Path(path).read_bytes())[0]
                checker.message("コミットの説明文", text, "（git が付けた説明の行かもしれません）")
            case ["push", url]:
                check_push(checker, url, sys.stdin.buffer.read().decode("utf-8", "replace"))
            case ["all"]:
                check_all(checker)
            case _:
                raise CheckError("使い方は tools/personal_info.py の先頭にあります")
    except CheckError as e:
        print(f"{LABEL} 検査できないので止めました：{e}")
        return 2

    if words is None:
        print(
            f"{LABEL} 個人の言葉の一覧が設定されていないので、その検査だけ飛ばしました"
            f"（設定：git config {CONFIG_KEY} <一覧のファイル>）"
        )
    for place in checker.unreadable:
        print(f"{LABEL} 注意：{place} は文字として読みきれません。目で確かめてください（画像など）")
    if not checker.found:
        checked = f"ファイルの中身 {len(checker.contents)} 件、コミット {checker.commits} 件"
        listed = f"。一覧の言葉は {len(words.personal)} 語" if words else ""
        print(f"{LABEL} 問題は見つかりませんでした（{checked}）{listed}")
        return 0
    print(f"{LABEL} {len(checker.found)} 件見つかったので止めました（見つけた言葉は表示しません）")
    for item in checker.found:
        print(f"  - {item}")
    if checker.commits:
        print("  コミット済みのものは履歴に残るので、コミットも作り直してください")
    return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.exit(main(sys.argv[1:]))
