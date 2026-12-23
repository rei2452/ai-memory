"""テストを同時に流すプログラムのテスト。失敗を見落とさないことを確かめる。"""

from __future__ import annotations

from pathlib import Path

import pytest
import run_tests
from conftest import HOOKS, Repo

INI = '[tool.pytest.ini_options]\nmarkers = ["slow: x", "ollama: x"]\n'
PASSING = "def test_ok() -> None:\n    pass\n"
FAILING = "def test_ng() -> None:\n    assert False, 'わざと失敗'\n"
SLOW = "import pytest\n\n\n@pytest.mark.slow\n"


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "pyproject.toml").write_text(INI, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(PASSING, encoding="utf-8")
    monkeypatch.setattr(run_tests, "ROOT", tmp_path)
    return tmp_path / "tests"


def test_one_failure_fails_the_whole_run(
    folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_tests.main([]) == 0
    (folder / "test_b.py").write_text(FAILING, encoding="utf-8")
    assert run_tests.main([]) == 1
    assert "わざと失敗" in capsys.readouterr().out


def test_slow_tests_run_only_when_asked(folder: Path) -> None:
    (folder / "test_b.py").write_text(PASSING + SLOW + FAILING, encoding="utf-8")
    assert run_tests.main([]) == 0
    assert run_tests.main(["--slow"]) == 1


def test_file_with_only_slow_tests_passes(folder: Path) -> None:
    (folder / "test_b.py").write_text(SLOW + PASSING, encoding="utf-8")
    assert run_tests.main([]) == 0
    assert run_tests.main(["--slow"]) == 0


def test_nothing_to_run_fails(folder: Path) -> None:
    (folder / "test_a.py").write_text(SLOW + FAILING, encoding="utf-8")
    assert run_tests.main([]) == 1


def test_hook_asks_for_slow_tests_when_needed() -> None:
    hook = (HOOKS / "pre-commit").read_text(encoding="utf-8")
    assert "tools/run_tests.py --staged" in hook


def test_unknown_option_stops(folder: Path) -> None:
    """打ち間違いで、時間のかかるテストを流さないまま通ったことにしない。"""
    with pytest.raises(SystemExit) as info:
        run_tests.main(["--Slow"])
    assert info.value.code != 0


def test_slow_tests_run_when_store_is_committed(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_tests, "ROOT", repo.path)
    ng = {"pyproject.toml": INI, "tests/test_b.py": PASSING + SLOW + FAILING}
    repo.add({**ng, "src/ai_memory/server.py": "x = 1\n"})
    assert run_tests.main(["--staged"]) == 0
    repo.add({"src/ai_memory/store.py": "x = 1\n"})
    assert run_tests.main(["--staged"]) == 1


@pytest.mark.parametrize("content", ["", "import no_such_module\n"])
def test_file_without_tests_fails(folder: Path, content: str) -> None:
    """書きかけや読み込めないファイルを、通ったことにしない。"""
    (folder / "test_b.py").write_text(content, encoding="utf-8")
    assert run_tests.main([]) == 1


def test_no_files_fails(folder: Path) -> None:
    (folder / "test_a.py").unlink()
    assert run_tests.main([]) == 1
