from pathlib import Path

import pytest


@pytest.fixture
def delivery_dir(tmp_path: Path) -> Path:
    """An isolated workspace's delivery directory for real local attachment fixtures."""
    path = tmp_path / "out"
    path.mkdir()
    return path
