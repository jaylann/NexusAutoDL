"""The e2e rig's own bookkeeping (tools/e2e/run_e2e.py); the flows need Windows."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.e2e.run_e2e import new_complete_files


@pytest.mark.parametrize(
    "name", ["__vortex_tmp_00000005", "mod.zip.crdownload", "mod.7z.part"]
)
def test_a_file_still_being_written_does_not_count(tmp_path: Path, name: str) -> None:
    # Vortex 2.12.0 writes to __vortex_tmp_<n> first; counting that passed a
    # flow before its file had arrived.
    (tmp_path / name).write_bytes(b"x")
    (tmp_path / "done.7z").write_bytes(b"xy")
    assert new_complete_files(tmp_path, set()) == {"done.7z": 2}
