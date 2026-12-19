"""Only operator configuration contains absolute filesystem paths."""

from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator, Field


def _absolute(path: Path) -> Path:
    if not path.is_absolute():
        raise ValueError("expected an absolute path")
    return path


AbsolutePath = Annotated[Path, Field(strict=False), AfterValidator(_absolute)]
