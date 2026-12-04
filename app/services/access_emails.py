"""Sending the queued access emails (runs as a FastAPI background task, after the response).

rag_app used Celery for this; here a background task with its own database session does the
same job: claim the row, send, record the outcome, and retry a couple of times on failure.
Delivery is at-least-once: SMTP can accept a message and then drop the connection, so a
duplicate email is possible, but a duplicate can never create a second account.

Logs carry only the delivery id, kind and outcome: never the recipient or the token.
"""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.security import invitation_token, token_hash
from app.db.models import AccessEmail, AccessRequest
from app.services.access_service import NOTIFICATION, delivery_still_wanted
from app.services.mailer import Mailer, MailerNotConfiguredError, MailerSetupError

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRY_DELAYS_SECONDS: tuple[float, ...] = (10, 30)  # waits before attempts 2 and 3
SEND_FAILED = "Email delivery failed. Check the SMTP settings, then retry."
NOT_CONFIGURED = str(MailerNotConfiguredError())


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    body: str


def build_email(delivery: AccessEmail, request: AccessRequest, settings: Settings) -> Email:
    url = settings.public_app_url.rstrip("/")
    if delivery.kind == NOTIFICATION:
        return Email(
            to=settings.owner_email,
            subject="Resume Parser AI: access request",
            body=(
                f"{request.email} requested access to Resume Parser AI.\n\n"
                f"Review requests after signing in:\n{url}/#admin\n\n"
                "Opening this link does not approve anyone."
            ),
        )
    assert request.token_version is not None and request.expires_at is not None
    token = invitation_token(request.id, request.token_version, settings)
    expires = request.expires_at.astimezone(UTC).strftime("%d %b %Y, %H:%M UTC")
    return Email(
        to=request.email,
        subject="Your Resume Parser AI access is approved",
        body=(
            "Your request was approved. Set your password using this single-use link:\n\n"
            f"{url}/#invite={token}\n\n"
            f"The link works until {expires}.\n"
            "If you did not request access, you can ignore this email."
        ),
    )


async def _claim(session: AsyncSession, delivery_id: uuid.UUID, settings: Settings) -> Email | None:
    """Lock the row, check it is still wanted, mark it `sending`. None means: don't send."""
    delivery = await session.scalar(
        select(AccessEmail).where(AccessEmail.id == delivery_id).with_for_update()
    )
    if delivery is None or delivery.status not in ("pending", "retrying"):
        return None
    if delivery.attempts >= MAX_ATTEMPTS:
        return None
    request = await session.scalar(
        select(AccessRequest).where(AccessRequest.id == delivery.request_id).with_for_update()
    )
    if request is None or not delivery_still_wanted(delivery, request):
        delivery.status = "cancelled"
        delivery.error = None
        await session.commit()
        return None
    if delivery.kind != NOTIFICATION:
        # If JWT_SECRET changed since approval, the emailed link could never work.
        token = invitation_token(request.id, request.token_version, settings)  # type: ignore[arg-type]
        if token_hash(token) != request.token_hash:
            delivery.status = "failed"
            delivery.error = "The signing secret changed since approval. Approve again."
            await session.commit()
            return None
    email = build_email(delivery, request, settings)
    if not email.to:
        delivery.status = "failed"
        delivery.error = NOT_CONFIGURED
        await session.commit()
        return None
    delivery.status = "sending"
    delivery.attempts += 1
    await session.commit()  # release the locks before talking to the mail server
    return email


async def _record(
    session: AsyncSession, delivery_id: uuid.UUID, *, status: str, error: str | None
) -> None:
    delivery = await session.get(AccessEmail, delivery_id)
    if delivery is not None:
        delivery.status = status
        delivery.error = error
        await session.commit()


async def deliver_once(
    delivery_id: uuid.UUID,
    session_factory: async_sessionmaker[AsyncSession],
    mailer: Mailer,
    settings: Settings,
) -> bool:
    """One attempt. Returns True when it failed in a way worth retrying."""
    async with session_factory() as session:
        email = await _claim(session, delivery_id, settings)
        if email is None:
            return False
        try:
            await mailer.send(to=email.to, subject=email.subject, body=email.body)
        except MailerSetupError as exc:
            await _record(session, delivery_id, status="failed", error=str(exc))
            logger.warning(
                "access_email_setup_error",
                extra={"delivery_id": str(delivery_id), "error_type": type(exc).__name__},
            )
            return False
        except Exception as exc:  # SMTP errors, timeouts, refused connections...
            delivery = await session.get(AccessEmail, delivery_id)
            retry = delivery is not None and delivery.attempts < MAX_ATTEMPTS
            await _record(
                session, delivery_id, status="retrying" if retry else "failed", error=SEND_FAILED
            )
            # The exception type only: provider messages can echo the recipient.
            logger.warning(
                "access_email_failed",
                extra={"delivery_id": str(delivery_id), "error_type": type(exc).__name__},
            )
            return retry
        await _record(session, delivery_id, status="sent", error=None)
        logger.info("access_email_sent", extra={"delivery_id": str(delivery_id)})
        return False


async def deliver_email(
    delivery_id: uuid.UUID,
    session_factory: async_sessionmaker[AsyncSession],
    mailer: Mailer,
    settings: Settings,
) -> None:
    """Background task: up to MAX_ATTEMPTS tries, waiting between them."""
    for delay in (*RETRY_DELAYS_SECONDS, None):
        try:
            retry = await deliver_once(delivery_id, session_factory, mailer, settings)
        except Exception:
            # e.g. the database went away. The row stays pending/sending; the admin can retry.
            logger.exception("access_email_task_error", extra={"delivery_id": str(delivery_id)})
            return
        if not retry or delay is None:
            return
        await asyncio.sleep(delay)
