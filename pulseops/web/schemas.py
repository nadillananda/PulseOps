"""Request bodies. Unknown fields are rejected so clients can't set things they shouldn't."""
from typing import Annotated, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

Password = Annotated[str, Field(min_length=1, max_length=256)]
Role = Literal["admin", "viewer"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginIn(Strict):
    username: Annotated[str, Field(min_length=1, max_length=64)]
    password: Password


class PasswordChangeIn(Strict):
    current_password: Password
    new_password: Password


class ResetIn(Strict):
    token: Annotated[str, Field(min_length=20, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")]
    new_password: Password


class UserCreateIn(Strict):
    username: Annotated[str, Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_.-]+$")]
    password: Password
    role: Role = "viewer"


class UserUpdateIn(Strict):
    role: Optional[Role] = None
    is_active: Optional[bool] = None


class TrashIn(Strict):
    # Ids from the last scan, never paths: the server decides what each id points to.
    ids: Annotated[List[Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]], Field(min_length=1, max_length=1000)]


class RuleUpdateIn(Strict):
    """Any of the three; the rest stays as it is."""

    threshold: Optional[Annotated[float, Field(allow_inf_nan=False)]] = None
    horizon_minutes: Optional[Annotated[int, Field(ge=1, le=7 * 24 * 60)]] = None
    enabled: Optional[bool] = None


class AgentCreateIn(Strict):
    name: Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]


class AgentUpdateIn(Strict):
    enabled: bool


class SampleIn(Strict):
    ts: Annotated[float, Field(allow_inf_nan=False)]
    metrics: Dict[Annotated[str, Field(max_length=40)], float]


class IngestIn(Strict):
    """What an agent sends: a batch of samples of its system metrics."""

    platform: Literal["darwin", "linux", "win32", "other"] = "other"
    samples: Annotated[List[SampleIn], Field(min_length=1, max_length=200)]
