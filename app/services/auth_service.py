"""Accounts: sign in, open registration, and looking up the signed-in user."""

import uuid

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import EmailAlreadyRegisteredError, InvalidCredentialsError
from app.core.security import hash_password, normalize_email, verify_password
from app.db.models import User


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_user(self, user_id: uuid.UUID) -> User | None:
        return await self.session.get(User, user_id)

    async def get_by_email(self, email: str) -> User | None:
        return await self.session.scalar(select(User).where(User.email == normalize_email(email)))

    async def authenticate(self, email: str, password: str) -> User:
        user = await self.get_by_email(email)
        # Argon2 is deliberately slow; keep it off the event loop. Runs for unknown emails too.
        stored_hash = user.password_hash if user is not None else None
        valid = await run_in_threadpool(verify_password, password, stored_hash)
        if user is None or not valid:
            raise InvalidCredentialsError()
        return user

    async def add_user(self, email: str, password: str, *, is_admin: bool = False) -> User:
        """Adds (flushes) a user; the caller commits."""
        password_hash = await run_in_threadpool(hash_password, password)
        user = User(email=normalize_email(email), password_hash=password_hash, is_admin=is_admin)
        try:
            async with self.session.begin_nested():  # a savepoint: a duplicate undoes only this
                self.session.add(user)
                await self.session.flush()
        except IntegrityError as exc:
            raise EmailAlreadyRegisteredError() from exc
        return user
