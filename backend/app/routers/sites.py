from __future__ import annotations

import hashlib
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Site
from app.db.session import get_db
from app.schemas.sites import SiteCreate, SiteCreateResponse, SiteRead, SiteUpdate

router = APIRouter(prefix="/api/v1/sites", tags=["sites"])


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
        enrollment_token=raw_token,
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
    site.enrollment_token = raw_token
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
    db.delete(site)
    db.commit()
