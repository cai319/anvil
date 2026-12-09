"""工具导入压缩包：根目录条目（``./``）不应被当成不安全路径。"""
from __future__ import annotations

import io
import tarfile
import zipfile

import pytest

from anvil.services import tool_import


def test_extract_tar_skips_root_dir_entry(tmp_path):
    archive = tmp_path / "bundle.tar.gz"
    with tarfile.open(archive, "w:gz") as tf:
        root = tarfile.TarInfo(".")
        root.type = tarfile.DIRTYPE
        tf.addfile(root)
        payload = b"ok"
        info = tarfile.TarInfo("./a.txt")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    dest = tmp_path / "dest"
    dest.mkdir()
    tool_import._extract_tar(archive, dest)
    assert (dest / "a.txt").read_bytes() == b"ok"


def test_extract_zip_skips_root_dir_entry(tmp_path):
    archive = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("./", b"")
        zf.writestr("./a.txt", b"ok")
    dest = tmp_path / "dest"
    dest.mkdir()
    tool_import._extract_zip(archive, dest)
    assert (dest / "a.txt").read_bytes() == b"ok"


@pytest.mark.parametrize("name", ["../escape", "/etc/passwd"])
def test_extract_tar_still_rejects_unsafe_paths(tmp_path, name):
    archive = tmp_path / "bad.tar.gz"
    with tarfile.open(archive, "w:gz") as tf:
        info = tarfile.TarInfo(name)
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(ValueError):
        tool_import._extract_tar(archive, tmp_path / "dest")
