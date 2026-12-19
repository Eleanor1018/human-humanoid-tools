"""Immutable receipts for trusted workers sharing a private artifact root."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from io import BufferedReader
from pathlib import Path

from pydantic import TypeAdapter

from .models import Artifact, Name


def directory(root: Path, project: str, job_id: str) -> Path:
    name = TypeAdapter(Name)
    path = root / name.validate_python(project) / name.validate_python(job_id)
    if not root.is_absolute() or path.resolve() != root.resolve() / project / job_id:
        raise ValueError("invalid output directory")
    return path


@contextmanager
def _read(directory: Path, name: str) -> Iterator[BufferedReader]:
    path = directory / TypeAdapter(Name).validate_python(name)
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError("invalid artifact")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with open(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("expected a regular artifact")
        yield stream


def receipt(folder: Path, name: str) -> Artifact:
    with _read(folder, name) as stream:
        size = os.fstat(stream.fileno()).st_size
        if not size:
            raise ValueError("empty artifact")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return Artifact(id=name, size_bytes=size, sha256=digest)


def snapshot(folder: Path, expected: Artifact, limit: int) -> bytes:
    """Return the exact bytes verified, without reopening a user-influenced path."""
    with _read(folder, expected.id) as stream:
        if expected.size_bytes > limit or os.fstat(stream.fileno()).st_size != expected.size_bytes:
            raise ValueError("artifact size mismatch")
        data = stream.read(expected.size_bytes + 1)
    if len(data) != expected.size_bytes or hashlib.sha256(data).hexdigest() != expected.sha256:
        raise ValueError("artifact hash mismatch")
    return data
