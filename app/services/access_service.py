"""Request-access flow, ported from rag_app.

1. A visitor asks for access. The owner gets an email. The response never says whether the
   email already has an account or a request.
2. The owner approves (or rejects) in the admin panel. Approval emails a single-use
   invitation link that expires after INVITATION_EXPIRE_DAYS.
3. The visitor opens the link, sets a password, and is signed in.

Every email is a row in `access_emails` first, then sent in the background, so a failed send
is visible in the admin panel and can be retried.
"""

import hmac
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import Settings
from app.core.errors import (
    AccessRequestConflictError,
    AccessRequestNotFoundError,
    EmailDeliveryNotFoundError,
    InvalidInvitationError,
    RateLimitedError,
)
from app.core.security import invitation_token, normalize_email, token_hash
from app.db.models import AccessEmail, AccessRequest, AccessRequestStatus, User
from app.services.auth_service import AuthService

NOTIFICATION = "notification"
INVITATION = "invitation"
# The same email re-asking within this window doesn't email the owner again.
RENOTIFY_AFTER = timedelta(hours=24)
# A delivery stuck in pending/sending this long (e.g. the server restarted) may be retried.
STALE_DELIVERY = timedelta(minutes=5)
# Serialises access requests so the hourly limit can't be overrun by parallel requests.
_REQUEST_LOCK_KEY = 7_204_311


def _now() -> datetime:
    return datetime.now(UTC)


def invitation_live(request: AccessRequest) -> bool:
    return (
        request.status == AccessRequestStatus.APPROVED
        and request.expires_at is not None
        and request.expires_at > _now()
    )


def delivery_still_wanted(delivery: AccessEmail, request: AccessRequest | None) -> bool:
    """Has the request changed since this email was queued? (e.g. approved, then rejected)."""
    if request is None:
        return False
    if delivery.kind == NOTIFICATION:
        return request.status == AccessRequestStatus.PENDING
    return invitation_live(request) and delivery.token_version == request.token_version


class AccessService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    # --- Visitors ---------------------------------------------------------------------------

    async def request_access(self, email: str) -> uuid.UUID | None:
        """Returns the id of a notification email to send, or None when there is nothing to do."""
        email = normalize_email(email)
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": _REQUEST_LOCK_KEY}
        )

        if await self.session.scalar(select(User.id).where(User.email == email)):
            return await self._nothing_to_send()
        request = await self.session.scalar(
            select(AccessRequest).where(AccessRequest.email == email).with_for_update()
        )
        if request is not None:
            if request.status == AccessRequestStatus.APPROVED and not invitation_live(request):
                self._reset(request)  # the invitation expired: ask the owner again
            elif request.status != AccessRequestStatus.PENDING:
                return await self._nothing_to_send()  # rejected, invited or registered
            elif await self._notified_recently(request.id):
                return await self._nothing_to_send()

        await self._check_hourly_limit()
        if request is None:
            await self.session.execute(
                insert(AccessRequest)
                .values(id=uuid.uuid4(), email=email, status=AccessRequestStatus.PENDING)
                .on_conflict_do_nothing(index_elements=["email"])
            )
            request = await self.session.scalar(
                select(AccessRequest).where(AccessRequest.email == email).with_for_update()
            )
            assert request is not None
        delivery = self._queue(request, NOTIFICATION)
        await self.session.flush()
        delivery_id = delivery.id
        await self.session.commit()
        return delivery_id

    async def check_invitation(self, token: str, *, lock: bool = False) -> AccessRequest:
        stmt = select(AccessRequest).where(AccessRequest.token_hash == token_hash(token))
        if lock:
            stmt = stmt.with_for_update()
        request = await self.session.scalar(stmt)
        if request is None or not invitation_live(request):
            raise InvalidInvitationError()
        return request

    async def register_invited(self, email: str, password: str, token: str) -> User:
        request = await self.check_invitation(token, lock=True)
        if not hmac.compare_digest(request.email, normalize_email(email)):
            raise InvalidInvitationError("Use the email address this invitation was sent to.")
        user = await AuthService(self.session).add_user(request.email, password)
        request.status = AccessRequestStatus.REGISTERED
        request.token_hash = None
        await self.session.commit()
        return user

    # --- Admin ------------------------------------------------------------------------------

    async def list_requests(
        self, *, status: AccessRequestStatus | None, limit: int, offset: int
    ) -> tuple[list[AccessRequest], int]:
        where = [] if status is None else [AccessRequest.status == status]
        total = await self.session.scalar(select(func.count(AccessRequest.id)).where(*where)) or 0
        stmt = (
            select(AccessRequest)
            .where(*where)
            .options(selectinload(AccessRequest.deliveries))
            .order_by(AccessRequest.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list((await self.session.scalars(stmt)).all()), total

    async def get_request(self, request_id: uuid.UUID) -> AccessRequest:
        stmt = (
            select(AccessRequest)
            .where(AccessRequest.id == request_id)
            .options(selectinload(AccessRequest.deliveries))
            .execution_options(populate_existing=True)
        )
        request = await self.session.scalar(stmt)
        if request is None:
            raise AccessRequestNotFoundError(details={"request_id": str(request_id)})
        return request

    async def approve(self, request_id: uuid.UUID, admin: User) -> uuid.UUID:
        """Approve (or re-send) an invitation. Returns the id of the email to send.

        Each approval makes a new token, so any earlier invitation link stops working.
        """
        request = await self._lock(request_id)
        if request.status == AccessRequestStatus.REGISTERED or await self.session.scalar(
            select(User.id).where(User.email == request.email)
        ):
            raise AccessRequestConflictError("An account already exists for this email.")
        request.status = AccessRequestStatus.APPROVED
        request.reviewed_by = admin.id
        request.token_version = uuid.uuid4()
        request.expires_at = _now() + timedelta(days=self.settings.invitation_expire_days)
        request.token_hash = token_hash(
            invitation_token(request.id, request.token_version, self.settings)
        )
        delivery = self._queue(request, INVITATION)
        await self.session.flush()
        delivery_id = delivery.id
        await self.session.commit()
        return delivery_id

    async def reject(self, request_id: uuid.UUID, admin: User) -> None:
        request = await self._lock(request_id)
        if request.status == AccessRequestStatus.REGISTERED:
            raise AccessRequestConflictError("This person has already registered.")
        self._reset(request)
        request.status = AccessRequestStatus.REJECTED
        request.reviewed_by = admin.id
        await self.session.commit()

    async def retry_email(self, delivery_id: uuid.UUID) -> uuid.UUID:
        delivery = await self.session.scalar(
            select(AccessEmail).where(AccessEmail.id == delivery_id).with_for_update()
        )
        if delivery is None:
            raise EmailDeliveryNotFoundError(details={"delivery_id": str(delivery_id)})
        stale = delivery.updated_at <= _now() - STALE_DELIVERY
        if delivery.status in ("sent", "cancelled") or (delivery.status != "failed" and not stale):
            raise AccessRequestConflictError("This email was already sent or is still being sent.")
        request = await self._lock(delivery.request_id)
        if not delivery_still_wanted(delivery, request):
            raise AccessRequestConflictError(
                "The request changed or the invitation expired. Use Approve to send a new one."
            )
        delivery.status = "pending"
        delivery.attempts = 0
        delivery.error = None
        await self.session.commit()
        return delivery.id

    # --- Helpers ----------------------------------------------------------------------------

    async def _lock(self, request_id: uuid.UUID) -> AccessRequest:
        request = await self.session.scalar(
            select(AccessRequest).where(AccessRequest.id == request_id).with_for_update()
        )
        if request is None:
            raise AccessRequestNotFoundError(details={"request_id": str(request_id)})
        return request

    def _queue(self, request: AccessRequest, kind: str) -> AccessEmail:
        delivery = AccessEmail(
            request_id=request.id,
            kind=kind,
            token_version=request.token_version if kind == INVITATION else None,
            status="pending",
            attempts=0,
        )
        self.session.add(delivery)
        return delivery

    @staticmethod
    def _reset(request: AccessRequest) -> None:
        request.status = AccessRequestStatus.PENDING
        request.token_version = None
        request.token_hash = None
        request.expires_at = None

    async def _notified_recently(self, request_id: uuid.UUID) -> bool:
        stmt = select(AccessEmail.id).where(
            AccessEmail.request_id == request_id,
            AccessEmail.kind == NOTIFICATION,
            AccessEmail.created_at > _now() - RENOTIFY_AFTER,
        )
        return (await self.session.scalar(stmt.limit(1))) is not None

    async def _check_hourly_limit(self) -> None:
        stmt = select(func.count(AccessEmail.id)).where(
            AccessEmail.kind == NOTIFICATION, AccessEmail.created_at > _now() - timedelta(hours=1)
        )
        if (await self.session.scalar(stmt) or 0) >= self.settings.access_requests_per_hour:
            await self.session.rollback()
            raise RateLimitedError("Too many access requests right now. Please try again later.")

    async def _nothing_to_send(self) -> uuid.UUID | None:
        await self.session.rollback()  # also releases the advisory lock
        return None
