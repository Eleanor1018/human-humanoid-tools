"""Fault injection for release resources that source imports cannot validate."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from zipfile import ZipFile

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "verify_wheel_contents", REPO / "scripts" / "verify_wheel_contents.py"
)
assert spec is not None and spec.loader is not None
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)

STATIC_ENTRIES = ("hhtools/web/static/index.html", "hhtools/remote/static/remote.html")


def _wheel(
    path: Path,
    *,
    omit: str = "",
    corrupt: str = "",
    extra: dict[str, bytes] | None = None,
) -> Path:
    static_files = {
        file.relative_to(REPO).as_posix(): file.read_bytes()
        for entry in STATIC_ENTRIES
        for file in sorted((REPO / entry).parent.rglob("*"))
        if file.is_file()
    }
    files = {
        **static_files,
        "hhtools/viewer/anatomy.py": b"",
        "hhtools/viewer/cache.py": b"",
        "hhtools/viewer/library.py": b"",
        "hhtools/io/isaaclab_trajectory.py": b"",
        "hhtools/py.typed": b"",
        **{name: (REPO / name).read_bytes() for name in verifier.NUMERICAL_RESOURCES},
        **(extra or {}),
    }
    with ZipFile(path, "w") as archive:
        for name, data in files.items():
            if name != omit:
                archive.writestr(name, b"stale or truncated data" if name == corrupt else data)
    return path


def test_accepts_matching_numerical_and_static_resources(tmp_path: Path) -> None:
    verifier.verify_wheel(_wheel(tmp_path / "complete.whl"))


@pytest.mark.parametrize("name", verifier.NUMERICAL_RESOURCES)
def test_rejects_missing_numerical_resource(tmp_path: Path, name: str) -> None:
    with pytest.raises(SystemExit, match="missing required files"):
        verifier.verify_wheel(_wheel(tmp_path / "missing.whl", omit=name))


@pytest.mark.parametrize("name", verifier.NUMERICAL_RESOURCES)
def test_rejects_changed_numerical_resource(tmp_path: Path, name: str) -> None:
    with pytest.raises(SystemExit, match="differs from source"):
        verifier.verify_wheel(_wheel(tmp_path / "corrupt.whl", corrupt=name))


@pytest.mark.parametrize("name", STATIC_ENTRIES)
def test_rejects_missing_static_entry(tmp_path: Path, name: str) -> None:
    with pytest.raises(SystemExit, match="missing required files"):
        verifier.verify_wheel(_wheel(tmp_path / "missing-entry.whl", omit=name))


@pytest.mark.parametrize(
    "name",
    [
        "hhtools/web/static/icons/sidebar/motion.svg",
        "hhtools/remote/static/icons/hhtools-motion.svg",
    ],
)
def test_rejects_missing_static_asset(tmp_path: Path, name: str) -> None:
    with pytest.raises(SystemExit, match="missing .* static files"):
        verifier.verify_wheel(_wheel(tmp_path / "missing-asset.whl", omit=name))


@pytest.mark.parametrize(
    "name",
    [
        "hhtools/web/static/assets/index-STALE123.js",
        "hhtools/remote/static/assets/remote-STALE123.js",
        "hhtools/web/static/remote.html",
    ],
)
def test_rejects_stale_static_asset(tmp_path: Path, name: str) -> None:
    with pytest.raises(SystemExit, match="stale or unexpected .* static files"):
        verifier.verify_wheel(_wheel(tmp_path / "stale.whl", extra={name: b"stale"}))


@pytest.mark.parametrize("name", STATIC_ENTRIES)
def test_rejects_changed_static_entry(tmp_path: Path, name: str) -> None:
    with pytest.raises(SystemExit, match="static file differs from source"):
        verifier.verify_wheel(_wheel(tmp_path / "stale-entry.whl", corrupt=name))


@pytest.mark.parametrize("name", STATIC_ENTRIES)
def test_rejects_duplicate_static_entry(tmp_path: Path, name: str) -> None:
    # A matching last entry would mask the stale first copy in ZipFile.read(name).
    wheel = _wheel(tmp_path / "duplicate.whl", corrupt=name)
    with ZipFile(wheel, "a") as archive, pytest.warns(UserWarning, match="Duplicate name"):
        archive.writestr(name, (REPO / name).read_bytes())
    with pytest.raises(SystemExit, match="duplicate .* static file"):
        verifier.verify_wheel(wheel)
