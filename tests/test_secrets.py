"""秘密情報の拒否のテスト。検出の関数と、store・道具での拒否。"""

from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest
from mcp import Client
from mcp_types import CallToolResult, TextContent

import ai_memory.secrets as secrets_module
from ai_memory.secrets import ACCOUNT, API_KEY, CARD, KINDS, MY_NUMBER, PASSWORD, find_secrets
from ai_memory.server import build_server
from ai_memory.store import MemoryStore, MemoryStoreError

# 検査用数字が合う 12 桁（12345678901 に検査用数字 8）
MY_NUMBER_OK = "123456789018"

FULL_WIDTH_CARD = "４１１１－１１１１－１１１１－１１１１"
CHOON_CARD = "４１１１ー１１１１ー１１１１ー１１１１"

# (種類, 文, エラーに出てはいけない値)
SECRET_EXAMPLES: list[tuple[str, str, str]] = [
    # カード番号：Luhn に通る 13〜19 桁
    (CARD, "4111111111111111", "4111111111111111"),
    (CARD, "カードは 4111 1111 1111 1111 です", "4111 1111 1111 1111"),
    (CARD, "5500-0000-0000-0004", "5500-0000-0000-0004"),
    (CARD, FULL_WIDTH_CARD, FULL_WIDTH_CARD),  # 全角
    (CARD, CHOON_CARD, CHOON_CARD),  # 長音符「ー」で区切る
    (CARD, "4111 1111 １１１１ 1111", "4111 1111 １１１１ 1111"),  # 全角まじり
    (CARD, "4222222222222", "4222222222222"),  # 13 桁
    (CARD, "アメックス 3782 822463 10005", "3782 822463 10005"),  # 4-6-5
    # マイナンバー：12 桁で検査用数字が合う
    (MY_NUMBER, MY_NUMBER_OK, MY_NUMBER_OK),
    (MY_NUMBER, "マイナンバー 1234 5678 9018", "1234 5678 9018"),
    (MY_NUMBER, "1234-5678-9018", "1234-5678-9018"),
    (MY_NUMBER, "１２３４５６７８９０１８", "１２３４５６７８９０１８"),
    # パスワード
    (PASSWORD, "パスワード: hunter22", "hunter22"),
    (PASSWORD, "パスワードは abcd1234", "abcd1234"),
    (PASSWORD, "パスワードは「hunter22」", "hunter22"),
    (PASSWORD, "パスワードは、hunter22", "hunter22"),
    (PASSWORD, "パスワード「hunter22」", "hunter22"),  # 区切りなしで、すぐかぎ括弧
    (PASSWORD, "Wi-Fi の password \"Secret!99\"", "Secret!99"),
    (PASSWORD, "パスワードは1Password8", "1Password8"),  # 管理ソフトの名前と違う
    (PASSWORD, "PIN '5555'", "5555"),
    (PASSWORD, '{"password": "hunter22"}', "hunter22"),  # JSON の書き方
    (PASSWORD, '"password":"hunter22"', "hunter22"),
    (PASSWORD, "パスワードは Proton Pass1", "Pass1"),  # 管理ソフトの名前に英数字が続く
    (PASSWORD, "パスワードは1Password、PINは5555", "5555"),  # 名前の後に本当の値
    # 管理ソフトの名前＋記号＋英数字は値
    (PASSWORD, "パスワードは Keeper!2024", "Keeper!2024"),
    (PASSWORD, "password: Bitwarden#1", "Bitwarden#1"),
    (PASSWORD, "password=LastPass.2024", "LastPass.2024"),
    (PASSWORD, "パスワードは「Dashlane_77」", "Dashlane_77"),
    (PASSWORD, "パスワードは Proton Pass!2024", "Pass!2024"),
    (PASSWORD, 'password: "hunter22"', "hunter22"),
    (PASSWORD, "パスワード 「hunter22」", "hunter22"),
    (PASSWORD, "Wi-Fi の password=Secret!99", "Secret!99"),
    (PASSWORD, "暗証番号は1234", "1234"),
    (PASSWORD, "PIN：５５５５", "５５５５"),  # 全角
    (PASSWORD, "ルーターの PASSWORD 9xYz8wVu", "9xYz8wVu"),
    # API キー・トークン
    (API_KEY, "sk-ant-api03-" + "a" * 40, "sk-ant-api03-" + "a" * 40),
    (API_KEY, "sk-" + "A1b2" * 12, "sk-" + "A1b2" * 12),
    (API_KEY, "ghp_" + "a1B2" * 9, "ghp_" + "a1B2" * 9),
    (API_KEY, "github_pat_" + "11ABCDEFG" * 4, "github_pat_" + "11ABCDEFG" * 4),
    (API_KEY, "鍵は " + "AKIA" + "IOSFODNN7EXAMPLE です", "AKIA" + "IOSFODNN7EXAMPLE"),
    (API_KEY, "xoxb-" + "1234567890-abcdefghij", "xoxb-" + "1234567890-abcdefghij"),
    (API_KEY, "-----BEGIN OPENSSH " + "PRIVATE KEY-----", "BEGIN OPENSSH " + "PRIVATE KEY"),
    # 口座番号：「口座」と同じ行の 7 桁（区切りを除いて数える）
    (ACCOUNT, "口座番号 1234567", "1234567"),
    (ACCOUNT, "給与の口座は普通 7654321", "7654321"),
    (ACCOUNT, "口座：１２３４５６７", "１２３４５６７"),  # 全角
    (ACCOUNT, "口座番号 123-4567", "123-4567"),
]

SAFE_EXAMPLES: list[str] = [
    "型番 AB-1CD2",
    "洗濯機は NA-LX129D",
    "電話 090-1234-5678",
    "電話 09012345678",
    "固定電話 03-1234-5678 と 090-1234-5678",
    "〒150-0001 03-1234-5678",  # 住所と電話が空白でつながる
    "2026-01-04 090-1234-5678",  # 日付と電話が空白でつながる
    "2026 01 09 1030",
    "2026-12-21 に購入",
    "2026年12月21日",
    "〒150-0001",
    "郵便番号 1500001",
    "4111111111111112",  # Luhn に通らない 16 桁
    "4111 1111 1111 1112",
    "123456789017",  # 検査用数字が合わない 12 桁
    "パスワードは保存しない",
    "password manager を使う",
    "PIN は 4 桁",
    "パスワード: ****",
    "パスワードは1Passwordで管理",  # 管理ソフトの名前は値ではない
    "password: Bitwarden.",
    "パスワードは KeePassXC に入れてある",
    "PIN は Keeper にある",
    "パスワード「LastPass」から移行",
    "password (optional)",
    # ASCII の引用符を閉じの側で使う、普通の文
    '<input type="password" name="pw">',
    'the "password" field is required',
    "'PIN' code entry",
    # 引用符を外すと 3 文字以下・伏せ字・管理ソフトの名前
    'password "abc"',
    'password "****"',
    'password: "abc"',
    'パスワード: "****"',
    "パスワード「abc」",
    "パスワード「****」",
    'password "1Password"',
    # 2 語の管理ソフトの名前
    "パスワードは Proton Pass で管理",
    "パスワードは Google パスワードマネージャーで管理",
    "パスワードは Apple のキーチェーン",
    "パスワードは iCloudキーチェーン",
    "パスワードは Last-Pass",
    "pink のスピン",
    "口座は楽天銀行",
    "1234567",  # 「口座」のない 7 桁
    "口座の話\n会員番号 1234567",  # 「口座」と別の行
    "sk-short",
]


@pytest.mark.parametrize(("kind", "text", "secret"), SECRET_EXAMPLES)
def test_secret_is_found(kind: str, text: str, secret: str) -> None:
    assert kind in find_secrets(text)


@pytest.mark.parametrize("text", SAFE_EXAMPLES)
def test_safe_text_is_not_found(text: str) -> None:
    assert find_secrets(text) == []


def test_every_kind_has_examples() -> None:
    assert {kind for kind, _, _ in SECRET_EXAMPLES} == set(KINDS)


def test_dates_next_to_phone_numbers_are_not_found() -> None:
    """日付と電話番号を空白でつないだ文を、1 つの番号とみなさない。"""
    phones = ["090-1234-5678", "03-1234-5678", "0120-123-456", "〒150-0001"]
    for month in range(1, 13):
        for day in range(1, 32):
            for date_text in (f"2026-{month:02}-{day:02}", f"2026 {month:02} {day:02}"):
                for phone in phones:
                    assert find_secrets(f"{date_text} {phone}") == [], (date_text, phone)


@pytest.mark.parametrize("name", secrets_module._PASSWORD_MANAGERS)
def test_every_password_manager_name_is_not_a_value(name: str) -> None:
    """一覧のどの名前も、値の位置にあって弾かれない（働かない項目がないことを確かめる）。"""
    assert find_secrets(f"パスワードは {name} で管理") == []
    assert find_secrets(f"password: {name}") == []
    if name.isascii():  # 日本語を含む値は、もともと値とみなさない
        for suffix in ("9", "!2024", ".2024", "#1"):
            assert find_secrets(f"password: {name}{suffix}") == [PASSWORD], suffix


def test_kinds_are_returned_in_order_without_duplicates() -> None:
    text = "口座 1234567、4111111111111111 と 5500000000000004、パスワード: hunter22"
    assert find_secrets(text) == [CARD, PASSWORD, ACCOUNT]


# ---- store での拒否 ----
MID = "possession/washing-machine"


@pytest.fixture
def store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(tmp_path / "memories")


def _save(store: MemoryStore, **fields: object) -> None:
    args: dict[str, object] = {
        "title": "洗濯機",
        "category": "possession",
        "summary": "AB-1CD2",
        "memory_id": MID,
    }
    args.update(fields)
    store.save(**args)  # type: ignore[arg-type]


def _forms(secret: str) -> set[str]:
    """エラーに出てはいけない値の形：そのまま、半角にそろえた形、数字だけの形（4 桁以上）。"""
    normalized = unicodedata.normalize("NFKC", secret)
    forms = {secret, normalized}
    digits = "".join(c for c in normalized if c.isdigit())
    if len(digits) >= 4:
        forms.add(digits)
    return forms


@pytest.mark.parametrize(("kind", "text", "secret"), SECRET_EXAMPLES)
@pytest.mark.parametrize("field", ["title", "summary", "body", "tags"])
def test_store_rejects_secret_without_showing_value(
    store: MemoryStore, kind: str, text: str, secret: str, field: str
) -> None:
    value: object = [text] if field == "tags" else text
    with pytest.raises(MemoryStoreError) as info:
        _save(store, **{field: value})
    message = str(info.value)
    assert kind in message
    assert field in message
    # 値そのもの（半角にそろえた形、数字だけの形も）がエラーに出ない
    assert secret in text
    for form in _forms(secret):
        assert form not in message, form
    # 何も書いていない（ファイルも履歴の git も作っていない）
    assert not (store.root / "possession").exists()
    assert not (store.root / ".git").exists()


def test_store_rejects_overwrite_and_keeps_old_content(store: MemoryStore) -> None:
    _save(store, summary="AB-1CD2")
    with pytest.raises(MemoryStoreError, match="カード番号"):
        _save(store, body="引き落とし 4111-1111-1111-1111")
    assert store.read(MID).body == ""
    assert len(store.history(MID)) == 1


@pytest.mark.parametrize("text", SAFE_EXAMPLES)
def test_store_saves_safe_text(store: MemoryStore, text: str) -> None:
    _save(store, body=text, tags=[text.splitlines()[0]])
    assert store.read(MID).body == text
    _save(store, title=text.splitlines()[0], summary=text.splitlines()[-1])
    assert store.read(MID).summary == text.splitlines()[-1]


@pytest.mark.parametrize(
    ("memory_id", "kind"),
    [
        ("possession/card-4111111111111111", CARD),
        ("possession/x-4111-1111-1111-1111", CARD),
        ("profile/my-number-1234-5678-9018", MY_NUMBER),
        ("knowledge/akiaiosfodnn7example", None),  # 小文字は AWS の形ではない
        ("project/phase-5-2026-12-22", None),
        ("possession/iphone-15-pro", None),
        ("possession/ab-1cd2", None),
        ("profile/phone-090-1234-5678", None),
    ],
)
def test_store_checks_id(store: MemoryStore, memory_id: str, kind: str | None) -> None:
    """id もファイル名と履歴に残るので、中身と同じように調べる。"""
    category = memory_id.split("/")[0]
    if kind is None:
        store.save(title="t", category=category, summary="s", memory_id=memory_id)
        return
    with pytest.raises(MemoryStoreError) as info:
        store.save(title="t", category=category, summary="s", memory_id=memory_id)
    message = str(info.value)
    assert kind in message
    assert f"{kind}（id）" in message
    assert memory_id.split("/")[1] not in message
    assert not (store.root / category).exists()
    assert not (store.root / ".git").exists()


def test_store_checks_one_line_form_of_title(store: MemoryStore) -> None:
    """title・summary は 1 行にまとめて保存されるので、その形で調べる。"""
    with pytest.raises(MemoryStoreError, match="口座番号"):
        _save(store, summary="口座\n1234567")


def test_hand_placed_file_is_not_checked(store: MemoryStore) -> None:
    path = store.root / "possession" / "card.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\ntitle: カード\nsummary: 手で置いた\n---\n4111 1111 1111 1111\n", encoding="utf-8"
    )
    assert store.read("possession/card").body == "4111 1111 1111 1111"
    assert "possession/card" in store.overview()
    assert [h.id for h in store.search("手で置いた")] == ["possession/card"]
    # ほかの記憶の保存も、手で置いたファイルに邪魔されない
    _save(store)
    assert store.read(MID).summary == "AB-1CD2"


# ---- 道具での拒否 ----
@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_save_tool_returns_kind_only(tmp_path: Path) -> None:
    async with Client(build_server(tmp_path / "memories")) as client:
        result = await client.call_tool(
            "memory_save",
            {
                "id": MID,
                "title": "洗濯機",
                "category": "possession",
                "summary": "AB-1CD2",
                "body": "パスワード: hunter22",
            },
        )
    assert isinstance(result, CallToolResult)
    assert result.is_error
    block = result.content[0]
    assert isinstance(block, TextContent)
    assert "パスワード" in block.text
    assert "hunter22" not in block.text
    assert not (tmp_path / "memories" / "possession").exists()


def test_secrets_module_depends_on_nothing_in_ai_memory() -> None:
    """依存のルール：secrets は ai_memory のほかのモジュールも mcp も使わない。"""
    import re

    import ai_memory.secrets as module

    source = Path(module.__file__).read_text(encoding="utf-8")
    imports = re.findall(r"^\s*(?:from|import) ([\w.]+)", source, re.MULTILINE)
    assert not [m for m in imports if m.startswith(("ai_memory", "mcp", "pydantic", "yaml"))]
