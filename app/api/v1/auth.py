"""Sign in, register, and request access."""

import uuid

from fastapi import APIRouter, BackgroundTasks, Request, status

from app.api.deps import CurrentUser, MailerDep, SessionDep, SettingsDep
from app.core.config import Settings
from app.core.errors import RegistrationClosedError
from app.core.security import create_access_token
from app.db.models import User
from app.schemas.auth import (
    AccessRequestCreate,
    AuthConfig,
    InvitationCheck,
    InvitationInfo,
    LoginRequest,
    MessageResponse,
    RegisterRequest,
    TokenResponse,
    UserPublic,
)
from app.schemas.common import error_responses
from app.services.access_emails import deliver_email
from app.services.access_service import AccessService
from app.services.auth_service import AuthService
from app.services.mailer import Mailer

router = APIRouter(prefix="/auth", tags=["auth"])

ACCESS_REQUEST_RECEIVED = (
    "If this email can be given access, the owner has been notified. You'll get an email with "
    "a sign-up link once your request is approved."
)


def send_in_background(
    background: BackgroundTasks,
    request: Request,
    delivery_id: uuid.UUID | None,
    mailer: Mailer,
    settings: Settings,
) -> None:
    """Queue the email to be sent after the response, with its own database session."""
    if delivery_id is not None:
        session_factory = request.app.state.db.session_factory
        background.add_task(deliver_email, delivery_id, session_factory, mailer, settings)


def token_response(user: User, settings: Settings) -> TokenResponse:
    token, expires_in = create_access_token(user.id, settings)
    return TokenResponse(access_token=token, expires_in=expires_in)


@router.get("/config", response_model=AuthConfig, summary="How new accounts are created")
async def auth_config(settings: SettingsDep) -> AuthConfig:
    return AuthConfig(registration_mode=settings.registration_mode)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Sign in with email and password",
    responses=error_responses(401, 422),
)
async def login(body: LoginRequest, session: SessionDep, settings: SettingsDep) -> TokenResponse:
    """Returns a bearer token. Send it as `Authorization: Bearer <token>` on other requests."""
    user = await AuthService(session).authenticate(body.email, body.password)
    return token_response(user, settings)


@router.get(
    "/me", response_model=UserPublic, summary="The signed-in user", responses=error_responses(401)
)
async def me(user: CurrentUser) -> UserPublic:
    return UserPublic.model_validate(user)


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an account (open mode, or with an invitation token)",
    responses=error_responses(400, 403, 409, 422),
)
async def register(
    body: RegisterRequest, session: SessionDep, settings: SettingsDep
) -> TokenResponse:
    """In `approval` mode (the default) a `token` from an invitation email is required, and the
    email must be the one the invitation was sent to. Returns a token, so you're signed in."""
    if settings.registration_mode == "closed":
        raise RegistrationClosedError()
    if settings.registration_mode == "approval":
        if body.token is None:
            raise RegistrationClosedError("Request access first; you'll get an invitation email.")
        user = await AccessService(session, settings).register_invited(
            body.email, body.password, body.token
        )
    else:
        user = await AuthService(session).add_user(body.email, body.password)
        await session.commit()
    return token_response(user, settings)


@router.post(
    "/access-requests",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask the owner for an account",
    responses=error_responses(403, 422, 429),
)
async def request_access(
    body: AccessRequestCreate,
    background: BackgroundTasks,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    mailer: MailerDep,
) -> MessageResponse:
    """Always answers the same way, so it can't be used to find out who has an account."""
    if settings.registration_mode != "approval":
        raise RegistrationClosedError("This app isn't taking access requests.")
    delivery_id = await AccessService(session, settings).request_access(body.email)
    send_in_background(background, request, delivery_id, mailer, settings)
    return MessageResponse(message=ACCESS_REQUEST_RECEIVED)


@router.post(
    "/invitations/validate",
    response_model=InvitationInfo,
    summary="Check an invitation link before showing the sign-up form",
    responses=error_responses(400, 422),
)
async def validate_invitation(
    body: InvitationCheck, session: SessionDep, settings: SettingsDep
) -> InvitationInfo:
    access = await AccessService(session, settings).check_invitation(body.token)
    assert access.expires_at is not None
    return InvitationInfo(email=access.email, expires_at=access.expires_at)
