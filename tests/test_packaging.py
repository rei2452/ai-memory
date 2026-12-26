"""拡張ファイル（Claude Desktop）とプラグイン（Claude Code）の設定を確かめる。"""

import json
import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from typing import Any

import build_mcpb
from conftest import Repo

ROOT = Path(__file__).resolve().parents[1]


def _json(path: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((ROOT / path).read_text(encoding="utf-8"))
    return data


def test_versions_match() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = next(p for p in lock["package"] if p["name"] == "ai-memory")
    versions = {
        project["version"],
        locked["version"],
        _json("packaging/mcpb/manifest.json")["version"],
        _json(".claude-plugin/plugin.json")["version"],
    }
    assert len(versions) == 1
    # 足した部品を uv.lock に入れ忘れると、入れた人の PC で起動できない
    wanted = {d.split(">")[0].split("[")[0] for d in project["dependencies"]}
    assert {d["name"] for d in locked["dependencies"]} == wanted


def test_install_does_not_depend_on_future_releases() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert all("==" in r for r in pyproject["build-system"]["requires"])
    assert pyproject["tool"]["uv"]["package"] is False
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"/archive/refs/tags/v{pyproject['project']['version']}.zip" in readme
    assert "/releases/latest/download/ai-memory.mcpb" in readme


def test_both_use_the_same_default_folder() -> None:
    from ai_memory.server import DEFAULT_DIR_NAME

    manifest = _json("packaging/mcpb/manifest.json")
    assert manifest["user_config"]["memory_dir"]["default"] == "${HOME}/" + DEFAULT_DIR_NAME
    assert manifest["server"]["mcp_config"]["env"] == {"AI_MEMORY_DIR": "${user_config.memory_dir}"}
    # プラグインは場所を指定しない（既定か、利用者の環境変数 AI_MEMORY_DIR を使う）
    server = _json(".claude-plugin/plugin.json")["mcpServers"]["ai-memory"]
    assert "AI_MEMORY_DIR" not in server["env"]


def test_plugin_keeps_python_in_its_own_folder() -> None:
    """既定の置き場所（AppData）だと、デスクトップアプリの中では Python を用意できない。"""
    env = _json(".claude-plugin/plugin.json")["mcpServers"]["ai-memory"]["env"]
    assert env["UV_PYTHON_INSTALL_DIR"] == "${CLAUDE_PLUGIN_DATA}/python"
    assert env["UV_PROJECT_ENVIRONMENT"] == "${CLAUDE_PLUGIN_DATA}/venv"


def test_bundle_has_only_committed_files(repo: Repo) -> None:
    names = [
        "main.py", "packaging/mcpb/manifest.json", "src/ai_memory/store.py",
        "pyproject.toml", "uv.lock", ".python-version", "README.md", "LICENSE",
    ]
    repo.commit({**{n: f"{n}\n" for n in names}, "tests/test_a.py": "x\n"})
    (repo.path / "src/ai_memory/memo.txt").write_text("コミットしていない", encoding="utf-8")
    (repo.path / "README.md").write_text("書きかけ", encoding="utf-8")
    with zipfile.ZipFile(build_mcpb.build(repo.path)) as bundle:
        found = {n: bundle.read(n).decode() for n in bundle.namelist()}
    assert found == {n.removeprefix("packaging/mcpb/"): f"{n}\n" for n in names}


def test_entry_point_reads_the_source_next_to_it(tmp_path: Path) -> None:
    """インストール済みの ai-memory や作業フォルダのファイルではなく、隣の src を使う。"""
    package = tmp_path / "app" / "src" / "ai_memory"
    package.mkdir(parents=True)
    shutil.copy(ROOT / "main.py", tmp_path / "app")
    (package / "__init__.py").touch()
    (package / "server.py").write_text("def main():\n    print('next to it')\n", encoding="utf-8")
    (tmp_path / "ai_memory.py").write_text("raise SystemExit('wrong file')\n", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, str(tmp_path / "app" / "main.py")],
        cwd=tmp_path, env={**os.environ, "AI_MEMORY_DIR": str(tmp_path / "memories")},
        stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False,
    )
    assert done.stdout.strip() == "next to it", done.stderr
