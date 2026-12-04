"""Owner-only endpoints: review access requests and re-send emails."""

import uuid

from fastapi import APIRouter, BackgroundTasks, Query, Request, status

from app.api.deps import AdminUser, MailerDep, SessionDep, SettingsDep
from app.api.v1.auth import send_in_background
from app.db.models import AccessRequestStatus
from app.schemas.auth import AccessRequestList, AccessRequestPublic, MessageResponse
from app.schemas.common import error_responses
from app.services.access_service import AccessService

router = APIRouter(prefix="/admin", tags=["admin"], responses=error_responses(401, 403))


@router.get("/access-requests", response_model=AccessRequestList, summary="List access requests")
async def list_access_requests(
    _: AdminUser,
    session: SessionDep,
    settings: SettingsDep,
    status_filter: AccessRequestStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> AccessRequestList:
    items, total = await AccessService(session, settings).list_requests(
        status=status_filter, limit=limit, offset=offset
    )
    return AccessRequestList(
        items=[AccessRequestPublic.model_validate(r) for r in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/access-requests/{request_id}/approve",
    response_model=AccessRequestPublic,
    summary="Approve, and email a sign-up link (again, if already approved)",
    responses=error_responses(404, 409),
)
async def approve_access_request(
    request_id: uuid.UUID,
    admin: AdminUser,
    background: BackgroundTasks,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    mailer: MailerDep,
) -> AccessRequestPublic:
    """Each approval makes a new link; earlier links for this request stop working."""
    service = AccessService(session, settings)
    delivery_id = await service.approve(request_id, admin)
    send_in_background(background, request, delivery_id, mailer, settings)
    return AccessRequestPublic.model_validate(await service.get_request(request_id))


@router.post(
    "/access-requests/{request_id}/reject",
    response_model=AccessRequestPublic,
    summary="Reject an access request",
    responses=error_responses(404, 409),
)
async def reject_access_request(
    request_id: uuid.UUID, admin: AdminUser, session: SessionDep, settings: SettingsDep
) -> AccessRequestPublic:
    service = AccessService(session, settings)
    await service.reject(request_id, admin)
    return AccessRequestPublic.model_validate(await service.get_request(request_id))


@router.post(
    "/access-emails/{delivery_id}/retry",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Try sending a failed email again",
    responses=error_responses(404, 409),
)
async def retry_access_email(
    delivery_id: uuid.UUID,
    _: AdminUser,
    background: BackgroundTasks,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    mailer: MailerDep,
) -> MessageResponse:
    await AccessService(session, settings).retry_email(delivery_id)
    send_in_background(background, request, delivery_id, mailer, settings)
    return MessageResponse(message="Sending again.")
