"""Claude Desktop 用の拡張ファイル dist/ai-memory.mcpb を作る。

使い方：python tools/build_mcpb.py
中身は手元のファイルではなく、最後のコミットから取る。コミットには個人情報の検査が済んでいて、
まだコミットしていないものや、git に入れていないものは混ざらない。
"""

import io
import shutil
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = "packaging/mcpb/"  # この中のファイルは、拡張ファイルの一番上に置く
CONTENTS = [
    PACKAGING, "main.py", "src/ai_memory/", "pyproject.toml", "uv.lock", ".python-version",
    "README.md", "LICENSE",
]


def build(root: Path) -> Path:
    """root の最後のコミットから拡張ファイルを作り、その場所を返す。"""
    # 改行を変えずに取り出す（uv.lock などを、どの PC で作っても同じ中身にする）
    cmd = [shutil.which("git") or "git", "-c", "core.autocrlf=false", "archive", "--format=zip",
           "HEAD", "--", *CONTENTS]
    done = subprocess.run(cmd, cwd=root, capture_output=True, check=True)  # noqa: S603 決まった引数
    out = root / "dist" / "ai-memory.mcpb"
    out.parent.mkdir(exist_ok=True)
    with (
        zipfile.ZipFile(io.BytesIO(done.stdout)) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle,
    ):
        for item in source.infolist():
            if not item.is_dir():
                name = item.filename.removeprefix(PACKAGING)
                info = zipfile.ZipInfo(name, item.date_time)
                info.compress_type = zipfile.ZIP_DEFLATED
                bundle.writestr(info, source.read(item))
    return out


if __name__ == "__main__":
    path = build(ROOT)
    print(f"{path}（{path.stat().st_size // 1024} KB）")
