from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import AdoptionEvent, ConfigTemplate, Device, Site
from app.db.session import get_db
from app.schemas.controller import (
    AdoptionEventRead,
    AgentAckRequest,
    AgentAckResponse,
    AgentConfigResponse,
    AgentInformRequest,
    AgentInformResponse,
    ConfigTemplateCreate,
    ConfigTemplateRead,
    ConfigTemplateUpdate,
    DeviceAdoptRequest,
    DevicePushConfigRequest,
    DeviceRead,
    DeviceUpdateRequest,
    FleetTopologyResponse,
    TopologyEdge,
    TopologyNode,
)
from app.schemas.enums import AdoptionState
from app.security import require_operator_auth
from app.services.config_compiler import compile_device_uci_batch

router = APIRouter(prefix="/api/v1", tags=["controller"])

_GATEWAY_ROLES = {"router", "mesh_router"}


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _normalize_mac(mac: str) -> str:
    return mac.strip().lower().replace("-", ":")


def _extract_bearer(authorization: str | None) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _require_device_secret(device: Device | None, authorization: str | None) -> Device:
    if device is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found")
    bearer = _extract_bearer(authorization)
    if (
        not bearer
        or not device.device_secret_hash
        or not secrets.compare_digest(device.device_secret_hash, _sha256(bearer))
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing device Bearer secret.",
        )
    return device


def _validate_device_template(
    db: Session,
    device: Device,
    template_id: str,
) -> ConfigTemplate:
    tpl = db.get(ConfigTemplate, template_id)
    if tpl is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Config template not found",
        )
    if tpl.site_id != device.site_id:
        raise HTTPException(
            status_code=422,
            detail="Config template belongs to a different site.",
        )
    return tpl


def _validate_uplink_device(
    db: Session,
    device: Device,
    uplink_device_id: str | None,
) -> str | None:
    if not uplink_device_id:
        return None
    cleaned = uplink_device_id.strip()
    if not cleaned:
        return None
    if cleaned == device.id:
        raise HTTPException(
            status_code=422,
            detail="A device cannot set itself as its own uplink.",
        )
    uplink = db.get(Device, cleaned)
    if uplink is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Uplink device not found.",
        )
    if uplink.site_id != device.site_id:
        raise HTTPException(
            status_code=422,
            detail="Uplink device belongs to a different site.",
        )
    visited: set[str] = {device.id}
    cursor: Device | None = uplink
    while cursor is not None:
        if cursor.id in visited:
            raise HTTPException(
                status_code=422,
                detail="Uplink assignment creates a cycle in the device topology.",
            )
        visited.add(cursor.id)
        cursor = db.get(Device, cursor.uplink_device_id) if cursor.uplink_device_id else None
    return cleaned


# ---------------------------------------------------------------------------
# Agent Wire Protocol: Inform, Config Pull, Ack
# ---------------------------------------------------------------------------


def _clear_suspended_version(device: Device) -> None:
    telemetry = dict(device.telemetry_json or {})
    if "suspended_config_version" in telemetry:
        telemetry.pop("suspended_config_version", None)
        device.telemetry_json = telemetry


@router.post("/agent/inform", response_model=AgentInformResponse)
def agent_inform(
    payload: AgentInformRequest,
    db: Annotated[Session, Depends(get_db)],
    authorization: Annotated[str | None, Header()] = None,
) -> AgentInformResponse:
    mac = _normalize_mac(payload.mac_address)
    bearer_secret = _extract_bearer(authorization)

    existing = db.scalar(select(Device).where(Device.mac_address == mac))
    site: Site | None = None
    if payload.site_id:
        site = db.get(Site, payload.site_id)
    elif (
        existing is not None
        and bearer_secret
        and existing.device_secret_hash
        and secrets.compare_digest(existing.device_secret_hash, _sha256(bearer_secret))
    ):
        site = db.get(Site, existing.site_id)
    elif payload.enrollment_token:
        token_hash = _sha256(payload.enrollment_token)
        site = db.scalar(select(Site).where(Site.enrollment_token_hash == token_hash))
    if site is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid site_id or enrollment_token.",
        )

    token_valid = bool(
        payload.enrollment_token
        and secrets.compare_digest(site.enrollment_token_hash, _sha256(payload.enrollment_token))
    )
    secret_valid = bool(
        existing
        and existing.device_secret_hash
        and bearer_secret
        and secrets.compare_digest(existing.device_secret_hash, _sha256(bearer_secret))
    )

    # Non-polluting loopback/HIL verification mode (stateless check even if SLIRP MAC collides)
    if payload.test_mode:
        if not token_valid and not secret_valid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication failed for agent inform.",
            )
        return AgentInformResponse(
            status="ok",
            adoption_state="test_verified",
            device_id=None,
            device_secret=None,
        )

    if existing is not None and existing.site_id != site.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Device is enrolled in a different site.",
        )

    if existing is None or existing.device_secret_hash is None:
        if not token_valid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication failed for agent inform.",
            )
    elif not secret_valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Valid device Bearer secret required for enrolled device.",
        )

    now = datetime.now(UTC)
    issued_secret: str | None = None

    if existing is None:
        if site.auto_adopt:
            issued_secret = secrets.token_urlsafe(32)
            state = AdoptionState.ADOPTED.value
            secret_hash = _sha256(issued_secret)
            event_type = "adopted"
        else:
            state = AdoptionState.PENDING_ADOPTION.value
            secret_hash = None
            event_type = "device_discovered"

        # Auto-infer uplink gateway if this is an AP/mesh satellite in a site with a gateway
        inferred_uplink_id: str | None = None
        role_val = payload.role or "router"
        if role_val not in _GATEWAY_ROLES:
            gw = db.scalar(
                select(Device)
                .where(Device.site_id == site.id, Device.role.in_(tuple(_GATEWAY_ROLES)))
                .order_by(Device.last_seen_at.desc())
            )
            if gw is not None:
                inferred_uplink_id = gw.id

        uplink_type = payload.uplink_type or (
            "mesh" if role_val == "mesh_node" else ("wired" if inferred_uplink_id else "unknown")
        )

        new_telemetry = dict(payload.telemetry or {})
        new_telemetry.pop("suspended_config_version", None)

        existing = Device(
            mac_address=mac,
            hostname=payload.hostname or f"node-{mac.replace(':', '')[-6:]}",
            site_id=site.id,
            role=role_val,
            hardware_target=payload.board_name or "unknown",
            hardware_profile=payload.model or payload.board_name or "unknown",
            openwrt_version=payload.openwrt_version or "unknown",
            adoption_state=state,
            ip_address=payload.ip_address or None,
            uplink_device_id=inferred_uplink_id,
            uplink_type=uplink_type,
            config_version_desired=1,
            config_version_applied=payload.config_version_applied or 0,
            device_secret_hash=secret_hash,
            last_seen_at=now,
            telemetry_json=new_telemetry,
        )
        db.add(existing)
        db.flush()
        db.add(
            AdoptionEvent(
                device_id=existing.id,
                event_type=event_type,
                severity="info",
                payload_json={"ip": payload.ip_address, "auto_adopt": site.auto_adopt},
            )
        )
    else:
        existing.ip_address = payload.ip_address or existing.ip_address
        existing.openwrt_version = payload.openwrt_version or existing.openwrt_version
        existing.last_seen_at = now
        prev_telemetry = dict(existing.telemetry_json or {})
        suspended_ver = prev_telemetry.get("suspended_config_version")
        new_telemetry = dict(payload.telemetry or {})
        if suspended_ver is not None:
            new_telemetry["suspended_config_version"] = suspended_ver
        else:
            new_telemetry.pop("suspended_config_version", None)
        existing.telemetry_json = new_telemetry
        if payload.config_version_applied is not None:
            existing.config_version_applied = payload.config_version_applied
        if payload.uplink_type:
            existing.uplink_type = payload.uplink_type

        if existing.adoption_state == AdoptionState.ADOPTING.value:
            issued_secret = secrets.token_urlsafe(32)
            existing.device_secret_hash = _sha256(issued_secret)
            existing.adoption_state = AdoptionState.ONLINE.value
            db.add(
                AdoptionEvent(
                    device_id=existing.id,
                    event_type="adopted",
                    severity="info",
                    payload_json={"ip": payload.ip_address},
                )
            )
        elif existing.adoption_state in (
            AdoptionState.ADOPTED.value,
            AdoptionState.OFFLINE.value,
        ) and secret_valid:
            existing.adoption_state = AdoptionState.ONLINE.value

    db.commit()
    db.refresh(existing)

    suspended = (existing.telemetry_json or {}).get("suspended_config_version")
    reported_desired = (
        existing.config_version_applied
        if suspended == existing.config_version_desired
        else existing.config_version_desired
    )

    return AgentInformResponse(
        status="ok",
        adoption_state=existing.adoption_state,
        device_id=existing.id,
        device_secret=issued_secret,
        config_version_desired=reported_desired,
    )


@router.get("/agent/config/{device_id}", response_model=AgentConfigResponse)
def agent_pull_config(
    device_id: str,
    db: Annotated[Session, Depends(get_db)],
    authorization: Annotated[str | None, Header()] = None,
) -> AgentConfigResponse:
    device = _require_device_secret(db.get(Device, device_id), authorization)
    if (device.telemetry_json or {}).get("suspended_config_version") == device.config_version_desired:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Config revision is suspended after failure; push or update config to retry.",
        )
    template = db.get(ConfigTemplate, device.template_id) if device.template_id else None
    site = db.get(Site, device.site_id)

    try:
        uci_batch, digest = compile_device_uci_batch(device, template, site)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    device.adoption_state = AdoptionState.PROVISIONING.value
    device.last_seen_at = datetime.now(UTC)
    db.add(
        AdoptionEvent(
            device_id=device.id,
            event_type="config_pulled",
            severity="info",
            payload_json={
                "config_version": device.config_version_desired,
                "template_id": device.template_id,
                "sha256": digest[:16],
            },
        )
    )
    db.commit()

    return AgentConfigResponse(
        device_id=device.id,
        config_version=device.config_version_desired,
        uci_batch=uci_batch,
        sha256=digest,
        template_name=template.name if template else None,
    )


@router.post("/agent/ack", response_model=AgentAckResponse)
def agent_ack(
    payload: AgentAckRequest,
    db: Annotated[Session, Depends(get_db)],
    authorization: Annotated[str | None, Header()] = None,
) -> AgentAckResponse:
    device = _require_device_secret(db.get(Device, payload.device_id), authorization)
    device.last_seen_at = datetime.now(UTC)

    if payload.status == "ok":
        device.config_version_applied = payload.config_version_applied
        device.adoption_state = AdoptionState.ONLINE.value
        _clear_suspended_version(device)
        db.add(
            AdoptionEvent(
                device_id=device.id,
                event_type="config_applied",
                severity="info",
                payload_json={"config_version_applied": payload.config_version_applied},
            )
        )
    elif payload.status == "rolled_back":
        device.adoption_state = AdoptionState.DEGRADED.value
        telemetry = dict(device.telemetry_json or {})
        telemetry["suspended_config_version"] = payload.config_version_applied
        device.telemetry_json = telemetry
        db.add(
            AdoptionEvent(
                device_id=device.id,
                event_type="config_rollback",
                severity="warning",
                payload_json={
                    "config_version_attempted": payload.config_version_applied,
                    "error_detail": payload.error_detail or "Auto-rolled back after connectivity loss.",
                },
            )
        )
    else:
        device.adoption_state = AdoptionState.ERROR.value
        telemetry = dict(device.telemetry_json or {})
        telemetry["suspended_config_version"] = payload.config_version_applied
        device.telemetry_json = telemetry
        db.add(
            AdoptionEvent(
                device_id=device.id,
                event_type="config_error",
                severity="error",
                payload_json={
                    "config_version_attempted": payload.config_version_applied,
                    "error_detail": payload.error_detail or "UCI apply failed.",
                },
            )
        )

    db.commit()
    db.refresh(device)
    return AgentAckResponse(
        status="ok",
        adoption_state=device.adoption_state,
        config_version_applied=device.config_version_applied,
    )


# ---------------------------------------------------------------------------
# Fleet Devices CRUD & Actions
# ---------------------------------------------------------------------------


@router.get(
    "/devices",
    response_model=list[DeviceRead],
    dependencies=[Depends(require_operator_auth)],
)
def list_devices(
    db: Annotated[Session, Depends(get_db)],
    site_id: str | None = None,
    adoption_state: str | None = None,
) -> list[Device]:
    stmt = select(Device).order_by(Device.last_seen_at.desc())
    if site_id:
        stmt = stmt.where(Device.site_id == site_id)
    if adoption_state:
        stmt = stmt.where(Device.adoption_state == adoption_state)
    return list(db.scalars(stmt).all())


@router.get(
    "/devices/{device_id}",
    response_model=DeviceRead,
    dependencies=[Depends(require_operator_auth)],
)
def get_device(
    device_id: str,
    db: Annotated[Session, Depends(get_db)],
) -> Device:
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found")
    return device


@router.patch(
    "/devices/{device_id}",
    response_model=DeviceRead,
    dependencies=[Depends(require_operator_auth)],
)
def update_device(
    device_id: str,
    payload: DeviceUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
) -> Device:
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found")

    validated_tpl: ConfigTemplate | None = None
    if (
        not payload.clear_template
        and payload.template_id is not None
        and payload.template_id != device.template_id
    ):
        validated_tpl = _validate_device_template(db, device, payload.template_id)

    has_uplink_update = payload.uplink_device_id is not None
    validated_uplink = (
        _validate_uplink_device(db, device, payload.uplink_device_id)
        if has_uplink_update
        else None
    )

    config_changed = False
    if payload.hostname is not None and payload.hostname.strip() != device.hostname:
        device.hostname = payload.hostname.strip()
        config_changed = True
    if payload.role is not None and payload.role != device.role:
        device.role = payload.role
        config_changed = True
    if payload.clear_template:
        if device.template_id is not None:
            device.template_id = None
            config_changed = True
    elif validated_tpl is not None:
        device.template_id = validated_tpl.id
        config_changed = True
    if has_uplink_update:
        device.uplink_device_id = validated_uplink
    if payload.uplink_type is not None:
        device.uplink_type = payload.uplink_type
    if payload.ip_address is not None:
        device.ip_address = payload.ip_address or None

    if config_changed:
        device.config_version_desired += 1
        _clear_suspended_version(device)
        db.add(
            AdoptionEvent(
                device_id=device.id,
                event_type="device_updated",
                severity="info",
                payload_json={
                    "hostname": device.hostname,
                    "role": device.role,
                    "template_id": device.template_id,
                    "config_version_desired": device.config_version_desired,
                },
            )
        )

    db.commit()
    db.refresh(device)
    return device


@router.post(
    "/devices/{device_id}/adopt",
    response_model=DeviceRead,
    dependencies=[Depends(require_operator_auth)],
)
def adopt_device(
    device_id: str,
    db: Annotated[Session, Depends(get_db)],
    payload: DeviceAdoptRequest | None = None,
) -> Device:
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found")

    validated_tpl = (
        _validate_device_template(db, device, payload.template_id)
        if payload and payload.template_id
        else None
    )
    has_uplink_update = bool(payload and payload.uplink_device_id)
    validated_uplink = (
        _validate_uplink_device(db, device, payload.uplink_device_id)
        if has_uplink_update and payload is not None
        else None
    )

    if payload and payload.role:
        device.role = payload.role
    if payload and payload.hostname:
        device.hostname = payload.hostname.strip()
    if validated_tpl is not None:
        device.template_id = validated_tpl.id
    if has_uplink_update:
        device.uplink_device_id = validated_uplink
    if payload and payload.uplink_type:
        device.uplink_type = payload.uplink_type

    device.adoption_state = AdoptionState.ADOPTING.value
    device.config_version_desired = max(1, device.config_version_desired)
    db.add(
        AdoptionEvent(
            device_id=device.id,
            event_type="adoption_approved",
            severity="info",
            payload_json={"role": device.role, "template_id": device.template_id},
        )
    )
    db.commit()
    db.refresh(device)
    return device


@router.post(
    "/devices/{device_id}/push-config",
    response_model=DeviceRead,
    dependencies=[Depends(require_operator_auth)],
)
def push_device_config(
    device_id: str,
    db: Annotated[Session, Depends(get_db)],
    payload: DevicePushConfigRequest | None = None,
) -> Device:
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found")

    validated_tpl = (
        _validate_device_template(db, device, payload.template_id)
        if payload and payload.template_id
        else None
    )
    if validated_tpl is not None:
        device.template_id = validated_tpl.id

    device.config_version_desired = max(device.config_version_desired, device.config_version_applied) + 1
    _clear_suspended_version(device)
    db.add(
        AdoptionEvent(
            device_id=device.id,
            event_type="config_pushed",
            severity="info",
            payload_json={
                "config_version_desired": device.config_version_desired,
                "template_id": device.template_id,
                "note": payload.note if payload else "",
            },
        )
    )
    db.commit()
    db.refresh(device)
    return device


@router.delete(
    "/devices/{device_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_operator_auth)],
)
def delete_device(
    device_id: str,
    db: Annotated[Session, Depends(get_db)],
) -> None:
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found")

    events = list(
        db.scalars(select(AdoptionEvent).where(AdoptionEvent.device_id == device.id)).all()
    )
    for ev in events:
        new_payload = dict(ev.payload_json or {})
        new_payload.setdefault("archived_device_id", device.id)
        new_payload.setdefault("archived_device_hostname", device.hostname)
        new_payload.setdefault("archived_device_mac", device.mac_address)
        new_payload.setdefault("archived_site_id", device.site_id)
        ev.payload_json = new_payload
        ev.device_id = None

    for child in db.scalars(select(Device).where(Device.uplink_device_id == device.id)).all():
        child.uplink_device_id = None

    db.add(
        AdoptionEvent(
            device_id=None,
            event_type="device_deleted",
            severity="warning",
            payload_json={
                "archived_device_id": device.id,
                "archived_device_hostname": device.hostname,
                "archived_device_mac": device.mac_address,
                "archived_site_id": device.site_id,
            },
        )
    )
    db.flush()
    db.delete(device)
    db.commit()


# ---------------------------------------------------------------------------
# Config Templates CRUD
# ---------------------------------------------------------------------------


def _serialize_template(db: Session, tpl: ConfigTemplate) -> ConfigTemplateRead:
    count = (
        db.scalar(select(func.count(Device.id)).where(Device.template_id == tpl.id)) or 0
    )
    wireless = dict(tpl.wireless_schema_json or {})
    raw_key = wireless.pop("key", None)
    if raw_key:
        wireless["has_key"] = True
    mesh = dict(tpl.mesh_schema_json or {})
    raw_mesh_key = mesh.pop("mesh_key", None)
    if raw_mesh_key:
        mesh["has_mesh_key"] = True
    return ConfigTemplateRead(
        id=tpl.id,
        site_id=tpl.site_id,
        name=tpl.name,
        role=tpl.role,
        network_schema_json=dict(tpl.network_schema_json or {}),
        wireless_schema_json=wireless,
        mesh_schema_json=mesh,
        version=tpl.version,
        updated_at=tpl.updated_at,
        assigned_device_count=int(count),
    )


@router.get(
    "/templates",
    response_model=list[ConfigTemplateRead],
    dependencies=[Depends(require_operator_auth)],
)
def list_templates(
    db: Annotated[Session, Depends(get_db)],
    site_id: str | None = None,
) -> list[ConfigTemplateRead]:
    stmt = select(ConfigTemplate).order_by(ConfigTemplate.updated_at.desc())
    if site_id:
        stmt = stmt.where(ConfigTemplate.site_id == site_id)
    return [_serialize_template(db, t) for t in db.scalars(stmt).all()]


@router.post(
    "/templates",
    response_model=ConfigTemplateRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_operator_auth)],
)
def create_template(
    payload: ConfigTemplateCreate,
    db: Annotated[Session, Depends(get_db)],
) -> ConfigTemplateRead:
    site = db.get(Site, payload.site_id)
    if site is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Site not found")

    wireless = dict(payload.wireless_schema_json)
    wireless.pop("has_key", None)
    mesh = dict(payload.mesh_schema_json)
    mesh.pop("has_mesh_key", None)
    tpl = ConfigTemplate(
        site_id=site.id,
        name=payload.name.strip(),
        role=payload.role,
        network_schema_json=dict(payload.network_schema_json),
        wireless_schema_json=wireless,
        mesh_schema_json=mesh,
        version=1,
    )
    db.add(tpl)
    db.commit()
    db.refresh(tpl)
    return _serialize_template(db, tpl)


@router.patch(
    "/templates/{template_id}",
    response_model=ConfigTemplateRead,
    dependencies=[Depends(require_operator_auth)],
)
def update_template(
    template_id: str,
    payload: ConfigTemplateUpdate,
    db: Annotated[Session, Depends(get_db)],
) -> ConfigTemplateRead:
    tpl = db.get(ConfigTemplate, template_id)
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Config template not found")

    if payload.name is not None:
        tpl.name = payload.name.strip()
    if payload.role is not None:
        tpl.role = payload.role
    if payload.network_schema_json is not None:
        tpl.network_schema_json = dict(payload.network_schema_json)
    if payload.wireless_schema_json is not None:
        next_wireless = dict(payload.wireless_schema_json)
        next_wireless.pop("has_key", None)
        if (
            "key" not in next_wireless
            and next_wireless.get("encryption") != "none"
            and (tpl.wireless_schema_json or {}).get("key")
        ):
            next_wireless["key"] = tpl.wireless_schema_json["key"]
        tpl.wireless_schema_json = next_wireless
    if payload.mesh_schema_json is not None:
        next_mesh = dict(payload.mesh_schema_json)
        next_mesh.pop("has_mesh_key", None)
        if "mesh_key" not in next_mesh and (tpl.mesh_schema_json or {}).get("mesh_key"):
            next_mesh["mesh_key"] = tpl.mesh_schema_json["mesh_key"]
        tpl.mesh_schema_json = next_mesh

    tpl.version += 1
    tpl.updated_at = datetime.now(UTC)

    # Cascade desired config version bump to every device assigned to this template
    assigned_devices = list(
        db.scalars(select(Device).where(Device.template_id == tpl.id)).all()
    )
    for dev in assigned_devices:
        dev.config_version_desired = max(dev.config_version_desired, dev.config_version_applied) + 1
        _clear_suspended_version(dev)
        db.add(
            AdoptionEvent(
                device_id=dev.id,
                event_type="template_updated",
                severity="info",
                payload_json={
                    "template_id": tpl.id,
                    "template_name": tpl.name,
                    "template_version": tpl.version,
                    "config_version_desired": dev.config_version_desired,
                },
            )
        )

    db.commit()
    db.refresh(tpl)
    return _serialize_template(db, tpl)


@router.delete(
    "/templates/{template_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_operator_auth)],
)
def delete_template(
    template_id: str,
    db: Annotated[Session, Depends(get_db)],
) -> None:
    tpl = db.get(ConfigTemplate, template_id)
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Config template not found")
    db.delete(tpl)
    db.commit()


# ---------------------------------------------------------------------------
# Fleet Topology & Audit Events
# ---------------------------------------------------------------------------


@router.get(
    "/fleet/topology",
    response_model=FleetTopologyResponse,
    dependencies=[Depends(require_operator_auth)],
)
def get_fleet_topology(
    db: Annotated[Session, Depends(get_db)],
    site_id: str | None = None,
) -> FleetTopologyResponse:
    sites_stmt = select(Site).order_by(Site.created_at.desc())
    if site_id:
        sites_stmt = sites_stmt.where(Site.id == site_id)
    sites = list(db.scalars(sites_stmt).all())
    site_map = {s.id: s for s in sites}

    dev_stmt = select(Device).order_by(Device.hostname.asc())
    if site_id:
        dev_stmt = dev_stmt.where(Device.site_id == site_id)
    devices = list(db.scalars(dev_stmt).all())

    tpl_ids = {d.template_id for d in devices if d.template_id}
    tpl_map: dict[str, ConfigTemplate] = {}
    if tpl_ids:
        for t in db.scalars(select(ConfigTemplate).where(ConfigTemplate.id.in_(tpl_ids))).all():
            tpl_map[t.id] = t

    nodes: list[TopologyNode] = []
    gateways_by_site: dict[str, str] = {}
    for d in devices:
        is_gw = d.role in _GATEWAY_ROLES
        if is_gw and d.site_id not in gateways_by_site:
            gateways_by_site[d.site_id] = d.id
        site_obj = site_map.get(d.site_id)
        tpl_obj = tpl_map.get(d.template_id) if d.template_id else None
        nodes.append(
            TopologyNode(
                id=d.id,
                hostname=d.hostname,
                mac_address=d.mac_address,
                site_id=d.site_id,
                site_name=site_obj.name if site_obj else "Unknown Site",
                role=d.role,
                adoption_state=d.adoption_state,
                ip_address=d.ip_address,
                openwrt_version=d.openwrt_version,
                hardware_profile=d.hardware_profile,
                template_id=d.template_id,
                template_name=tpl_obj.name if tpl_obj else None,
                uplink_device_id=d.uplink_device_id,
                uplink_type=d.uplink_type,
                config_version_desired=d.config_version_desired,
                config_version_applied=d.config_version_applied,
                tier="gateway" if is_gw else "downstream",
                last_seen_at=d.last_seen_at,
                telemetry_json=dict(d.telemetry_json or {}),
            )
        )

    device_ids = {d.id for d in devices}
    edges: list[TopologyEdge] = []
    for n in nodes:
        if n.uplink_device_id and n.uplink_device_id in device_ids and n.uplink_device_id != n.id:
            edges.append(
                TopologyEdge(
                    source=n.uplink_device_id,
                    target=n.id,
                    link_type=n.uplink_type if n.uplink_type != "unknown" else "wired",
                    inferred=False,
                )
            )
        elif n.tier == "downstream" and n.site_id in gateways_by_site:
            gw_id = gateways_by_site[n.site_id]
            if gw_id != n.id:
                edges.append(
                    TopologyEdge(
                        source=gw_id,
                        target=n.id,
                        link_type="mesh" if n.role == "mesh_node" else "wired",
                        inferred=True,
                    )
                )

    summary = {
        "total_sites": len(sites),
        "total_devices": len(nodes),
        "online": sum(1 for n in nodes if n.adoption_state in ("online", "adopted")),
        "pending_adoption": sum(1 for n in nodes if n.adoption_state in ("pending_adoption", "adopting")),
        "degraded": sum(1 for n in nodes if n.adoption_state in ("degraded", "error")),
        "offline": sum(1 for n in nodes if n.adoption_state == "offline"),
    }

    return FleetTopologyResponse(
        sites=[
            {
                "id": s.id,
                "name": s.name,
                "controller_url": s.controller_url,
                "country_code": s.country_code,
                "auto_adopt": s.auto_adopt,
            }
            for s in sites
        ],
        nodes=nodes,
        edges=edges,
        summary=summary,
    )


@router.get(
    "/fleet/events",
    response_model=list[AdoptionEventRead],
    dependencies=[Depends(require_operator_auth)],
)
def list_fleet_events(
    db: Annotated[Session, Depends(get_db)],
    site_id: str | None = None,
    device_id: str | None = None,
    limit: int = 50,
) -> list[AdoptionEventRead]:
    safe_limit = max(1, min(limit, 200))
    stmt = select(AdoptionEvent).order_by(AdoptionEvent.created_at.desc(), AdoptionEvent.id.desc())

    if not device_id and not site_id:
        events = list(db.scalars(stmt.limit(safe_limit)).all())
    else:
        site_dev_ids = (
            set(db.scalars(select(Device.id).where(Device.site_id == site_id)).all())
            if site_id
            else set()
        )
        events = []
        for ev in db.scalars(stmt.execution_options(yield_per=200)):
            payload_meta = ev.payload_json or {}
            if device_id:
                matches = (
                    ev.device_id == device_id
                    or payload_meta.get("archived_device_id") == device_id
                )
            else:
                matches = (
                    (ev.device_id is not None and ev.device_id in site_dev_ids)
                    or payload_meta.get("archived_site_id") == site_id
                )
            if matches:
                events.append(ev)
                if len(events) >= safe_limit:
                    break

    needed_dev_ids = {ev.device_id for ev in events if ev.device_id}
    host_map: dict[str, str] = {}
    if needed_dev_ids:
        for d in db.scalars(select(Device).where(Device.id.in_(needed_dev_ids))).all():
            host_map[d.id] = d.hostname

    return [
        AdoptionEventRead(
            id=ev.id,
            device_id=ev.device_id,
            device_hostname=(
                host_map.get(ev.device_id)
                if ev.device_id
                else (ev.payload_json or {}).get("archived_device_hostname")
            ),
            event_type=ev.event_type,
            severity=ev.severity,
            payload_json=dict(ev.payload_json or {}),
            created_at=ev.created_at,
        )
        for ev in events
    ]
