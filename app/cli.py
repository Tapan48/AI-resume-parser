"""Admin commands.

    python -m app.cli create-admin --email you@example.com

Creates the owner's account, or makes an existing account an admin and sets its password.
The password is asked for (or read from stdin when piped), never passed as an argument, so it
doesn't end up in shell history. Resumes uploaded before accounts existed are given to it.
"""

import argparse
import asyncio
import getpass
import sys

from pydantic import ValidationError
from sqlalchemy import update

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.models import Resume
from app.db.session import Database
from app.schemas.auth import RegisterRequest
from app.services.auth_service import AuthService


def read_password() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    password = getpass.getpass("Password (8+ characters): ")
    if password != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords don't match.")
    return password


async def create_admin(email: str, password: str, settings: Settings | None = None) -> None:
    database = Database(settings or get_settings())
    try:
        async with database.session_factory() as session:
            auth = AuthService(session)
            user = await auth.get_by_email(email)
            if user is None:
                user = await auth.add_user(email, password, is_admin=True)
                action = "Created admin"
            else:
                user.is_admin = True
                user.password_hash = await asyncio.to_thread(hash_password, password)
                action = "Made admin (password updated)"
            claimed = await session.execute(
                update(Resume).where(Resume.owner_id.is_(None)).values(owner_id=user.id)
            )
            await session.commit()
            print(f"{action}: {user.email}")
            if claimed.rowcount:  # type: ignore[attr-defined]
                print(f"Gave {claimed.rowcount} existing resume(s) to this account.")  # type: ignore[attr-defined]
    finally:
        await database.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="Create or promote the admin account")
    admin.add_argument("--email", required=True)
    args = parser.parse_args(argv)

    password = read_password()
    try:
        # Same rules as the API's sign-up form.
        body = RegisterRequest(email=args.email, password=password)
    except ValidationError as exc:
        problems = "; ".join(f"{e['loc'][0]}: {e['msg']}" for e in exc.errors())
        raise SystemExit(f"Invalid input: {problems}") from None
    asyncio.run(create_admin(body.email, body.password))


if __name__ == "__main__":
    main()
