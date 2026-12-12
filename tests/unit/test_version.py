"""Keep the release version in this checkout aligned with the project metadata."""

import tomllib
from pathlib import Path

import unifi_mcp


def test_version_matches_project() -> None:
    root = Path(__file__).resolve().parents[2]
    assert Path(unifi_mcp.__file__).resolve() == root / "src/unifi_mcp/__init__.py"
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert unifi_mcp.__version__ == project["version"]
