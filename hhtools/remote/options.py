"""Pure data contracts shared by the controller and the isolated worker adapters."""

from pydantic import BaseModel, ConfigDict, Field

from .models import Kind, Name


class _Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    seed: int = Field(default=0, ge=0, le=2**31 - 1)


class Train(_Options):
    iterations: int = Field(default=1500, ge=1, le=2**31 - 1)
    num_envs: int = Field(default=2048, ge=1, le=2**20)
    resume: Name | None = None
    init: Name | None = None


class Evaluate(_Options):
    checkpoint: Name
    record: bool = False


class Retarget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    backend: Kind | None = None
    limit_frames: int | None = Field(default=None, ge=1)
