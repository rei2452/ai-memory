"""秘密情報らしき文字列の検出。MCP にも store にも依存しない純粋な関数だけを置く。

見つけた値そのものは返さず、種類の名前だけを返す（エラーの文に値を載せないため）。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

CARD = "カード番号"
MY_NUMBER = "マイナンバー"
PASSWORD = "パスワード"  # noqa: S105 種類の名前で、パスワードの値ではない
API_KEY = "API キー・トークン"
ACCOUNT = "口座番号"
KINDS: tuple[str, ...] = (CARD, MY_NUMBER, PASSWORD, API_KEY, ACCOUNT)

# 数字の区切りとして扱う文字（NFKC で全角は半角になる。ハイフンの仲間は個別に足す）。
# 「ー」（長音符）は、日本語入力でハイフンのつもりで打たれることがあるので入れる
_SEPARATORS = " -\u2010\u2011\u2012\u2013\u2014\u2015\u2212\u30fc"
_SEP = f"[{re.escape(_SEPARATORS)}]"
# 区切り 1 文字ずつでつながった数字の並び（前後は数字以外）
_DIGIT_RUN = re.compile(rf"(?<!\d)\d+(?:{_SEP}\d+)*(?!\d)")

_PASSWORD_WORD = r"(?:パスワード|暗証番号|password|passwd|(?<![a-z])pin(?![a-z]))"  # noqa: S105 検出用の言葉
# 区切り（: や = や「は」）をはさむとき：値は空白を含まない ASCII の 4 文字以上。
# 言葉と区切りの間の閉じの引用符（JSON の "password": "…" など）は許す。
# 区切りの後の読点・かぎ括弧・引用符（「パスワードは「abcd1234」」など）は読み飛ばす
_OPENERS = "、,「『\"'“‘(（【[<〈《"
_PASSWORD_WITH_SEP = re.compile(
    rf"{_PASSWORD_WORD}[\"']?\s*(?:[:=]|は)[\s{re.escape(_OPENERS)}]*(?P<value>[!-~]{{4,}})",
    re.IGNORECASE,
)
# 区切りなしで空白だけをはさむとき：「password manager」のような普通の言葉と分けるため、
# 数字を含む値だけを当たりにする
_PASSWORD_NO_SEP = re.compile(
    rf"{_PASSWORD_WORD}\s+(?P<value>(?=[!-~]*\d)[!-~]{{4,}})", re.IGNORECASE
)
# 区切りなしで、すぐにかぎ括弧・引用符が来るとき（「パスワード「abcd1234」」など）。
# 丸括弧は「password (optional)」のような補足と区別できないので入れない。
# 開き専用の全角のかっこは、後ろに空白があってもよい
_QUOTES = "「『“‘【"
_PASSWORD_QUOTED = re.compile(
    rf"{_PASSWORD_WORD}\s*[{re.escape(_QUOTES)}]\s*(?P<value>[!-~]{{4,}})", re.IGNORECASE
)
# ASCII の " と ' は開きにも閉じにも使う（type="password" name="pw" など）ので、すぐ後に値が
# 始まり、同じ引用符で閉じているときだけを当たりにする
_PASSWORD_ASCII_QUOTED = re.compile(
    rf"{_PASSWORD_WORD}\s*(?P<q>[\"'])(?P<value>[!-~]+?)(?P=q)", re.IGNORECASE
)
# 伏せ字（**** など）は値ではない
_MASKED = re.compile(r"^[*xX?•●]+$")
# よく知られたパスワード管理ソフトの名前は値ではない（「パスワードは1Passwordで管理」など）。
# 小文字にし空白・ハイフンを除いた形で、値の語（2 語の名前なら次の語まで）と比べる
_PASSWORD_MANAGERS: tuple[str, ...] = (
    "1password",
    "bitwarden",
    "vaultwarden",
    "keepassxc",
    "keepassx",
    "keepass",
    "lastpass",
    "dashlane",
    "nordpass",
    "roboform",
    "enpass",
    "keeper",
    "protonpass",
    "googleパスワードマネージャー",
    "googlepasswordmanager",
    "icloudキーチェーン",
    "icloudkeychain",
    "appleのキーチェーン",
    "applekeychain",
    "icloud",
    "keychain",
    "キーチェーン",
)
_MANAGER_LOOKAHEAD = 40  # 2 語の名前の残りを探す、値の後ろからの文字数
# 値の前後から外す引用符・かっこ・句読点
_LEADING_PUNCTUATION = "\"'“‘([{<"
_TRAILING_PUNCTUATION = ".,;:!?)]}>'\"”’"
_MIN_PASSWORD_LENGTH = 4

_NOT_WORD = r"(?<![A-Za-z0-9_])"
_API_KEYS = re.compile(
    "|".join(
        [
            _NOT_WORD + r"sk-[A-Za-z0-9_-]{20,}",  # OpenAI、Anthropic（sk-ant-…）など
            _NOT_WORD + r"gh[pousr]_[A-Za-z0-9]{36,}",  # GitHub
            _NOT_WORD + r"github_pat_[A-Za-z0-9_]{22,}",  # GitHub（細かい権限のトークン）
            _NOT_WORD + r"(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Z])",  # AWS
            _NOT_WORD + r"xox[abposr]-[A-Za-z0-9-]{10,}",  # Slack
            _NOT_WORD + r"AIza[0-9A-Za-z_-]{35}",  # Google
            _NOT_WORD + r"glpat-[A-Za-z0-9_-]{20,}",  # GitLab
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----",  # 秘密鍵
        ]
    )
)

_ACCOUNT_WORD = "口座"


def _normalize(text: str) -> str:
    """全角の数字・英字・記号を半角にそろえる。"""
    return unicodedata.normalize("NFKC", text)


def _digits(run: str) -> str:
    return "".join(c for c in run if c.isdigit())


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        n = int(c)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _my_number_ok(digits: str) -> bool:
    """マイナンバー（12 桁）の最後の 1 桁が検査用数字として合うか。"""
    body, check = digits[:11], int(digits[11])
    total = 0
    for n in range(1, 12):  # n は検査用数字のすぐ左から数えた位置
        p = int(body[11 - n])
        q = n + 1 if n <= 6 else n - 5
        total += p * q
    remainder = total % 11
    expected = 0 if remainder <= 1 else 11 - remainder
    return check == expected


# 区切りをはさむとき、カード番号・マイナンバーとみなす桁の区切り方。
# 空白でつながった別々の数字（「2026-01-04 090-1234-5678」のような日付と電話番号）を、
# 1 つの番号とみなさないため、よく使われる区切り方だけに絞る
_CARD_GROUPS = frozenset(
    {
        (4, 4, 4, 4),  # Visa、Mastercard、JCB など 16 桁
        (4, 4, 4, 4, 3),  # 19 桁
        (4, 4, 4, 1),  # 13 桁
        (4, 6, 5),  # American Express 15 桁
        (4, 6, 4),  # Diners 14 桁
    }
)
_MY_NUMBER_GROUPS = frozenset({(4, 4, 4)})


def _numbers(text: str, groups: frozenset[tuple[int, ...]]) -> Iterable[str]:
    """区切りのない数字の塊と、groups の区切り方に合う並びを、数字だけにして返す。"""
    for m in _DIGIT_RUN.finditer(text):
        parts = re.split(_SEP, m.group())
        yield from parts
        if tuple(len(p) for p in parts) in groups:
            yield "".join(parts)


def _has_card(text: str) -> bool:
    return any(13 <= len(d) <= 19 and _luhn_ok(d) for d in _numbers(text, _CARD_GROUPS))


def _has_my_number(text: str) -> bool:
    return any(len(d) == 12 and _my_number_ok(d) for d in _numbers(text, _MY_NUMBER_GROUPS))


def _names_password_manager(text: str, m: re.Match[str]) -> bool:
    """一致 m の値の語が、パスワード管理ソフトの名前そのものか。

    値の語（前後の引用符・句読点を外したもの）が名前と同じなら名前とみなす。2 語の名前
    （「Proton Pass」「Google パスワードマネージャー」）は、値の語が名前の頭と同じで、
    そのすぐ後の文字が名前の残りと同じときに名前とみなす。名前に記号や英数字が続く
    （「Keeper!2024」「Proton Pass1」）なら値とみなす。
    """
    word = _normalize_name(_strip_punctuation(m.group("value")))
    for name in _PASSWORD_MANAGERS:
        if word == name:
            return True
        if word and name.startswith(word):
            following = text[m.end("value") : m.end("value") + _MANAGER_LOOKAHEAD]
            rest = _normalize_name(following.lstrip())
            remainder = name[len(word) :]
            if rest.startswith(remainder) and _ends_name(rest[len(remainder) :]):
                return True
    return False


def _normalize_name(text: str) -> str:
    return re.sub(r"[\s\-]+", "", text).lower()


def _strip_punctuation(value: str) -> str:
    return value.lstrip(_LEADING_PUNCTUATION).rstrip(_TRAILING_PUNCTUATION)


def _ends_name(after: str) -> bool:
    """名前の後ろが、名前の終わりとみなせるか（何もない、日本語が続く、句読点で終わる）。"""
    if not after:
        return True
    if not after[0].isascii():
        return True
    return after[0] in _TRAILING_PUNCTUATION and (len(after) == 1 or not after[1].isascii())


def _is_password_value(text: str, m: re.Match[str]) -> bool:
    """一致 m の値が、パスワードの値に見えるか。

    前後の引用符・句読点を外してから調べる。4 文字未満、伏せ字、パスワード管理ソフトの名前は
    値とみなさない。
    """
    value = _strip_punctuation(m.group("value"))
    if len(value) < _MIN_PASSWORD_LENGTH or _MASKED.fullmatch(value):
        return False
    return not _names_password_manager(text, m)


def _has_password(text: str) -> bool:
    return any(
        _is_password_value(text, m)
        for pattern in (
            _PASSWORD_WITH_SEP,
            _PASSWORD_NO_SEP,
            _PASSWORD_QUOTED,
            _PASSWORD_ASCII_QUOTED,
        )
        for m in pattern.finditer(text)
    )


def _has_api_key(text: str) -> bool:
    return _API_KEYS.search(text) is not None


def _has_account(text: str) -> bool:
    """「口座」と同じ行に、区切りを除いて 7 桁になる数字の並びがあるか。"""
    return any(
        _ACCOUNT_WORD in line
        and any(len(_digits(m.group())) == 7 for m in _DIGIT_RUN.finditer(line))
        for line in text.splitlines()
    )


_CHECKS = (
    (CARD, _has_card),
    (MY_NUMBER, _has_my_number),
    (PASSWORD, _has_password),
    (API_KEY, _has_api_key),
    (ACCOUNT, _has_account),
)


def find_secrets(text: str) -> list[str]:
    """text に含まれる秘密情報の種類を、KINDS の順に重複なく返す。なければ空のリスト。"""
    normalized = _normalize(text)
    return [kind for kind, check in _CHECKS if check(normalized)]
