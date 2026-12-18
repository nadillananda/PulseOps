"""Request bodies. Unknown fields are rejected so clients can't set things they shouldn't."""
from typing import Annotated, Literal, Optional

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
