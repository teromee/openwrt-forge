from __future__ import annotations

import hashlib
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import AdoptionEvent, Device, Site
from app.db.session import get_db
from app.schemas.sites import (
    SiteCreate,
    SiteCreateResponse,
    SiteRead,
    SiteTokenResponse,
    SiteUpdate,
)
from app.security import (
    decrypt_secret_at_rest,
    encrypt_secret_at_rest,
    require_operator_auth,
)

router = APIRouter(
    prefix="/api/v1/sites",
    tags=["sites"],
    dependencies=[Depends(require_operator_auth)],
)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@router.get("", response_model=list[SiteRead])
def list_sites(db: Annotated[Session, Depends(get_db)]) -> list[Site]:
    stmt = select(Site).order_by(Site.created_at.desc())
    return list(db.scalars(stmt).all())


@router.post("", response_model=SiteCreateResponse, status_code=status.HTTP_201_CREATED)
def create_site(
    payload: SiteCreate,
    db: Annotated[Session, Depends(get_db)],
) -> SiteCreateResponse:
    raw_token = secrets.token_urlsafe(24)
    site = Site(
        name=payload.name.strip(),
        timezone=payload.timezone.strip(),
        country_code=payload.country_code.upper(),
        controller_url=payload.controller_url.rstrip("/"),
        enrollment_token=None,
        enrollment_token_enc=encrypt_secret_at_rest(raw_token),
        enrollment_token_hash=_hash_token(raw_token),
        auto_adopt=payload.auto_adopt,
    )
    db.add(site)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Site '{payload.name}' already exists.",
        ) from exc
    db.refresh(site)

    return SiteCreateResponse(
        id=site.id,
        name=site.name,
        timezone=site.timezone,
        country_code=site.country_code,
        controller_url=site.controller_url,
        auto_adopt=site.auto_adopt,
        created_at=site.created_at,
        enrollment_token=raw_token,
    )


@router.get("/{site_id}/enrollment-token", response_model=SiteTokenResponse)
def get_site_enrollment_token(
    site_id: str,
    db: Annotated[Session, Depends(get_db)],
) -> SiteTokenResponse:
    site = db.get(Site, site_id)
    if site is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Site not found")
    if not site.enrollment_token_enc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This site's enrollment token was created before encrypted auto-fill was enabled. "
                "Click 'Rotate Token' once on the site card under Sites & Adoption to store a retrievable token."
            ),
        )
    try:
        plaintext = decrypt_secret_at_rest(site.enrollment_token_enc)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Could not decrypt this site's stored enrollment token "
                "(encryption key changed or payload corrupted). Rotate the site token once to regenerate it."
            ),
        ) from exc
    return SiteTokenResponse(
        site_id=site.id,
        name=site.name,
        enrollment_token=plaintext,
    )


@router.patch("/{site_id}", response_model=SiteRead)
def update_site(
    site_id: str,
    payload: SiteUpdate,
    db: Annotated[Session, Depends(get_db)],
) -> Site:
    site = db.get(Site, site_id)
    if site is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Site not found")

    if payload.name is not None:
        site.name = payload.name.strip()
    if payload.timezone is not None:
        site.timezone = payload.timezone.strip()
    if payload.country_code is not None:
        site.country_code = payload.country_code.upper()
    if payload.controller_url is not None:
        site.controller_url = payload.controller_url.rstrip("/")
    if payload.auto_adopt is not None:
        site.auto_adopt = payload.auto_adopt

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Site name '{site.name}' already exists.",
        ) from exc
    db.refresh(site)
    return site


@router.post("/{site_id}/rotate-token", response_model=SiteCreateResponse)
def rotate_site_token(
    site_id: str,
    db: Annotated[Session, Depends(get_db)],
) -> SiteCreateResponse:
    site = db.get(Site, site_id)
    if site is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Site not found")

    raw_token = secrets.token_urlsafe(24)
    site.enrollment_token = None
    site.enrollment_token_enc = encrypt_secret_at_rest(raw_token)
    site.enrollment_token_hash = _hash_token(raw_token)
    db.commit()
    db.refresh(site)

    return SiteCreateResponse(
        id=site.id,
        name=site.name,
        timezone=site.timezone,
        country_code=site.country_code,
        controller_url=site.controller_url,
        auto_adopt=site.auto_adopt,
        created_at=site.created_at,
        enrollment_token=raw_token,
    )


@router.delete("/{site_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_site(
    site_id: str,
    db: Annotated[Session, Depends(get_db)],
) -> None:
    site = db.get(Site, site_id)
    if site is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Site not found")

    site_devices = list(db.scalars(select(Device).where(Device.site_id == site_id)).all())
    dev_by_id = {d.id: d for d in site_devices}
    if dev_by_id:
        events = list(
            db.scalars(
                select(AdoptionEvent).where(AdoptionEvent.device_id.in_(list(dev_by_id.keys())))
            ).all()
        )
        for ev in events:
            dev = dev_by_id.get(ev.device_id or "")
            new_payload = dict(ev.payload_json or {})
            if dev is not None:
                new_payload.setdefault("archived_device_id", dev.id)
                new_payload.setdefault("archived_device_hostname", dev.hostname)
                new_payload.setdefault("archived_device_mac", dev.mac_address)
            new_payload.setdefault("archived_site_id", site.id)
            new_payload.setdefault("archived_site_name", site.name)
            ev.payload_json = new_payload
            ev.device_id = None

    db.add(
        AdoptionEvent(
            device_id=None,
            event_type="site_deleted",
            severity="warning",
            payload_json={
                "archived_site_id": site.id,
                "archived_site_name": site.name,
                "deleted_device_count": len(site_devices),
            },
        )
    )
    db.flush()
    db.delete(site)
    db.commit()
