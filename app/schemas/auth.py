"""Accounts, login and access requests."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

# Long enough to resist guessing; capped so hashing a huge "password" can't tie up the CPU.
Password = Annotated[str, Field(min_length=8, max_length=128)]
InvitationToken = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]


class AuthConfig(BaseModel):
    """What the sign-in screen should offer."""

    registration_mode: Literal["approval", "open", "closed"]


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class RegisterRequest(BaseModel):
    email: EmailStr
    password: Password
    # Required when REGISTRATION_MODE=approval: the token from the invitation email.
    token: InvitationToken | None = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(description="Seconds until the token expires.")


class UserPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    is_admin: bool
    created_at: datetime


class AccessRequestCreate(BaseModel):
    email: EmailStr


class MessageResponse(BaseModel):
    message: str


class InvitationCheck(BaseModel):
    token: InvitationToken


class InvitationInfo(BaseModel):
    email: str
    expires_at: datetime


class AccessEmailPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: Literal["notification", "invitation"]
    status: Literal["pending", "sending", "retrying", "sent", "failed", "cancelled"]
    attempts: int
    error: str | None
    created_at: datetime
    updated_at: datetime


class AccessRequestPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    status: Literal["pending", "approved", "rejected", "registered"]
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime
    deliveries: list[AccessEmailPublic] = Field(default_factory=list)


class AccessRequestList(BaseModel):
    items: list[AccessRequestPublic]
    total: int
    limit: int
    offset: int
