"""Request access → owner email → approve → invitation email → register → signed in."""

import re
import smtplib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import AccessEmail, AccessRequest, User
from app.main import create_app
from app.services import access_emails
from app.services.access_service import AccessService
from app.services.mailer import MailerLoginRejectedError, MailerNotConfiguredError
from tests.conftest import OWNER_EMAIL, make_client
from tests.fakes import FakeMailer

VISITOR = "visitor@example.com"
GENERIC = "If this email can be given access"


async def ask(client: AsyncClient, email: str = VISITOR) -> None:
    response = await client.post("/api/v1/auth/access-requests", json={"email": email})
    assert response.status_code == 202, response.text
    assert response.json()["message"].startswith(GENERIC)


async def only_request(admin_client: AsyncClient) -> dict:  # type: ignore[type-arg]
    body = (await admin_client.get("/api/v1/admin/access-requests")).json()
    assert body["total"] == 1
    return body["items"][0]  # type: ignore[no-any-return]


def invite_token(fake_mailer: FakeMailer) -> str:
    match = re.search(r"/#invite=([0-9a-f]{64})", fake_mailer.sent[-1].body)
    assert match, fake_mailer.sent[-1].body
    return match.group(1)


async def test_full_flow(
    anon_client: AsyncClient, admin_client: AsyncClient, fake_mailer: FakeMailer
) -> None:
    await ask(anon_client, "  Visitor@Example.com ")

    # 1. The owner is told, with a link to the admin panel (which approves nothing by itself).
    [note] = fake_mailer.sent
    assert note.to == OWNER_EMAIL
    assert VISITOR in note.body
    assert "https://resume.example.com/#admin" in note.body

    request = await only_request(admin_client)
    assert request["email"] == VISITOR
    assert request["status"] == "pending"
    assert [(d["kind"], d["status"], d["attempts"]) for d in request["deliveries"]] == [
        ("notification", "sent", 1)
    ]

    # 2. The owner approves; the visitor gets a single-use link.
    approved = await admin_client.post(f"/api/v1/admin/access-requests/{request['id']}/approve")
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    invitation = fake_mailer.sent[-1]
    assert invitation.to == VISITOR
    assert "https://resume.example.com/#invite=" in invitation.body
    token = invite_token(fake_mailer)

    # 3. The link checks out and names the invited email.
    checked = await anon_client.post("/api/v1/auth/invitations/validate", json={"token": token})
    assert checked.status_code == 200
    assert checked.json()["email"] == VISITOR

    # A different email can't use it.
    wrong = await anon_client.post(
        "/api/v1/auth/register",
        json={"email": "someone@else.com", "password": "visitor-password", "token": token},
    )
    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "INVALID_INVITATION"

    # 4. Register: signed in straight away.
    registered = await anon_client.post(
        "/api/v1/auth/register",
        json={"email": VISITOR, "password": "visitor-password", "token": token},
    )
    assert registered.status_code == 201
    headers = {"Authorization": f"Bearer {registered.json()['access_token']}"}
    assert (await anon_client.get("/api/v1/resumes", headers=headers)).status_code == 200

    # 5. The link is used up, and the request is closed.
    again = await anon_client.post("/api/v1/auth/invitations/validate", json={"token": token})
    assert again.status_code == 400
    assert (await only_request(admin_client))["status"] == "registered"
    conflict = await admin_client.post(f"/api/v1/admin/access-requests/{request['id']}/approve")
    assert conflict.status_code == 409

    # 6. The new account can sign in with its password.
    login = await anon_client.post(
        "/api/v1/auth/login", json={"email": VISITOR, "password": "visitor-password"}
    )
    assert login.status_code == 200


async def test_existing_account_gets_the_same_answer_and_no_email(
    anon_client: AsyncClient, user: User, fake_mailer: FakeMailer
) -> None:
    await ask(anon_client, user.email)
    assert fake_mailer.sent == []


async def test_asking_twice_emails_the_owner_once(
    anon_client: AsyncClient, fake_mailer: FakeMailer
) -> None:
    await ask(anon_client)
    await ask(anon_client)
    assert len(fake_mailer.sent) == 1


async def test_asking_again_after_a_day_reminds_the_owner(
    anon_client: AsyncClient, session: AsyncSession, fake_mailer: FakeMailer
) -> None:
    await ask(anon_client)
    await session.execute(
        update(AccessEmail).values(created_at=datetime.now(UTC) - timedelta(days=2))
    )
    await session.commit()
    await ask(anon_client)
    assert len(fake_mailer.sent) == 2


@pytest.fixture
async def strict_app(settings: Settings, fake_mailer: FakeMailer) -> AsyncIterator[FastAPI]:
    from app.api.deps import get_mailer

    app = create_app(settings.model_copy(update={"access_requests_per_hour": 2}))
    app.dependency_overrides[get_mailer] = lambda: fake_mailer
    async with app.router.lifespan_context(app):
        yield app


async def test_hourly_limit_across_all_visitors(
    strict_app: FastAPI, fake_mailer: FakeMailer
) -> None:
    async with make_client(strict_app) as ac:
        await ask(ac, "one@example.com")
        await ask(ac, "two@example.com")
        response = await ac.post(
            "/api/v1/auth/access-requests", json={"email": "three@example.com"}
        )
        assert response.status_code == 429
        assert response.json()["error"]["code"] == "RATE_LIMITED"
        # Someone already waiting is not affected (no new email is needed).
        await ask(ac, "one@example.com")
    assert len(fake_mailer.sent) == 2


async def test_approving_again_revokes_the_earlier_link(
    anon_client: AsyncClient, admin_client: AsyncClient, fake_mailer: FakeMailer
) -> None:
    await ask(anon_client)
    request_id = (await only_request(admin_client))["id"]
    await admin_client.post(f"/api/v1/admin/access-requests/{request_id}/approve")
    first = invite_token(fake_mailer)
    await admin_client.post(f"/api/v1/admin/access-requests/{request_id}/approve")
    second = invite_token(fake_mailer)

    assert first != second
    validate = "/api/v1/auth/invitations/validate"
    assert (await anon_client.post(validate, json={"token": first})).status_code == 400
    assert (await anon_client.post(validate, json={"token": second})).status_code == 200


async def test_rejected_request_link_stops_working_and_asking_again_is_quiet(
    anon_client: AsyncClient, admin_client: AsyncClient, fake_mailer: FakeMailer
) -> None:
    await ask(anon_client)
    request_id = (await only_request(admin_client))["id"]
    await admin_client.post(f"/api/v1/admin/access-requests/{request_id}/approve")
    token = invite_token(fake_mailer)

    rejected = await admin_client.post(f"/api/v1/admin/access-requests/{request_id}/reject")
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    validate = "/api/v1/auth/invitations/validate"
    assert (await anon_client.post(validate, json={"token": token})).status_code == 400

    sent = len(fake_mailer.sent)
    await ask(anon_client)  # same answer, but the owner isn't bothered again
    assert len(fake_mailer.sent) == sent


async def test_expired_invitation(
    anon_client: AsyncClient,
    admin_client: AsyncClient,
    session: AsyncSession,
    fake_mailer: FakeMailer,
) -> None:
    await ask(anon_client)
    request_id = (await only_request(admin_client))["id"]
    await admin_client.post(f"/api/v1/admin/access-requests/{request_id}/approve")
    token = invite_token(fake_mailer)
    await session.execute(
        update(AccessRequest).values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    await session.execute(
        update(AccessEmail).values(created_at=datetime.now(UTC) - timedelta(days=8))
    )
    await session.commit()

    validate = "/api/v1/auth/invitations/validate"
    assert (await anon_client.post(validate, json={"token": token})).status_code == 400
    registered = await anon_client.post(
        "/api/v1/auth/register",
        json={"email": VISITOR, "password": "visitor-password", "token": token},
    )
    assert registered.status_code == 400

    # Asking again puts the request back in front of the owner.
    await ask(anon_client)
    assert fake_mailer.sent[-1].to == OWNER_EMAIL
    assert (await only_request(admin_client))["status"] == "pending"


async def test_send_is_retried_then_succeeds(
    anon_client: AsyncClient, admin_client: AsyncClient, fake_mailer: FakeMailer
) -> None:
    fake_mailer.failures.append(smtplib.SMTPServerDisconnected("dropped"))
    await ask(anon_client)
    [delivery] = (await only_request(admin_client))["deliveries"]
    assert (delivery["status"], delivery["attempts"], delivery["error"]) == ("sent", 2, None)


async def test_failed_send_can_be_retried_by_the_admin(
    anon_client: AsyncClient, admin_client: AsyncClient, fake_mailer: FakeMailer
) -> None:
    fake_mailer.failures.extend(smtplib.SMTPServerDisconnected("dropped") for _ in range(3))
    await ask(anon_client)
    [delivery] = (await only_request(admin_client))["deliveries"]
    assert delivery["status"] == "failed"
    assert delivery["attempts"] == access_emails.MAX_ATTEMPTS
    assert delivery["error"] == access_emails.SEND_FAILED
    assert "dropped" not in delivery["error"]  # provider messages are never shown
    assert fake_mailer.sent == []

    retry = await admin_client.post(f"/api/v1/admin/access-emails/{delivery['id']}/retry")
    assert retry.status_code == 202
    [delivery] = (await only_request(admin_client))["deliveries"]
    assert (delivery["status"], delivery["attempts"]) == ("sent", 1)
    assert len(fake_mailer.sent) == 1

    # Nothing left to retry.
    again = await admin_client.post(f"/api/v1/admin/access-emails/{delivery['id']}/retry")
    assert again.status_code == 409


@pytest.mark.parametrize("error", [MailerNotConfiguredError, MailerLoginRejectedError])
async def test_email_setup_errors_fail_without_retrying(
    anon_client: AsyncClient,
    admin_client: AsyncClient,
    fake_mailer: FakeMailer,
    error: type[Exception],
) -> None:
    fake_mailer.failures.append(error())
    await ask(anon_client)
    [delivery] = (await only_request(admin_client))["deliveries"]
    assert (delivery["status"], delivery["attempts"]) == ("failed", 1)
    assert "SMTP_USERNAME" in delivery["error"]


async def test_email_for_a_changed_request_is_cancelled(
    session: AsyncSession, admin: User, settings: Settings, fake_mailer: FakeMailer, app: FastAPI
) -> None:
    service = AccessService(session, settings)
    delivery_id = await service.request_access(VISITOR)
    assert delivery_id is not None
    request = await session.scalar(select(AccessRequest))
    assert request is not None
    await service.reject(request.id, admin)  # rejected before the email went out

    factory = app.state.db.session_factory
    await access_emails.deliver_email(delivery_id, factory, fake_mailer, settings)
    delivery = await session.get(AccessEmail, delivery_id, populate_existing=True)
    assert delivery is not None and delivery.status == "cancelled"
    assert fake_mailer.sent == []


async def test_a_sent_email_is_not_sent_twice(
    session: AsyncSession, settings: Settings, fake_mailer: FakeMailer, app: FastAPI
) -> None:
    delivery_id = await AccessService(session, settings).request_access(VISITOR)
    assert delivery_id is not None
    factory = app.state.db.session_factory
    await access_emails.deliver_email(delivery_id, factory, fake_mailer, settings)
    await access_emails.deliver_email(delivery_id, factory, fake_mailer, settings)
    assert len(fake_mailer.sent) == 1


async def test_admin_can_filter_requests_by_status(
    anon_client: AsyncClient, admin_client: AsyncClient
) -> None:
    await ask(anon_client, "a@example.com")
    await ask(anon_client, "b@example.com")
    items = (await admin_client.get("/api/v1/admin/access-requests")).json()["items"]
    await admin_client.post(f"/api/v1/admin/access-requests/{items[0]['id']}/reject")

    pending = await admin_client.get("/api/v1/admin/access-requests", params={"status": "pending"})
    assert [r["email"] for r in pending.json()["items"]] == [items[1]["email"]]


async def test_unknown_ids_are_404(admin_client: AsyncClient) -> None:
    missing = "00000000-0000-0000-0000-000000000000"
    for path in (
        f"/api/v1/admin/access-requests/{missing}/approve",
        f"/api/v1/admin/access-requests/{missing}/reject",
        f"/api/v1/admin/access-emails/{missing}/retry",
    ):
        assert (await admin_client.post(path)).status_code == 404
