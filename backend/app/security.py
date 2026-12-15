from __future__ import annotations

import re
import secrets
import shlex
from typing import Annotated

from fastapi import Header, HTTPException, Query, WebSocket, status

from app.config import settings

_PASSWD_PIPE_RE = re.compile(
    r"printf\s+'%s\\n%s\\n'\s+.*?\s+\|\s+passwd\s+([^\s;|&>]+)",
)
_SSH_HEREDOC_RE = re.compile(
    r"mkdir\s+-p\s+/etc/dropbear\s*\n.*?(?=^|\n)EOF_SSH(?:\nchmod\s+0600\s+/etc/dropbear/authorized_keys)?",
    re.DOTALL,
)
_SSH_HEREDOC_SIMPLE_RE = re.compile(
    r"cat\s+<<\s+'?EOF_SSH'?\s+>>?\s+/etc/dropbear/authorized_keys\n.*?\nEOF_SSH",
    re.DOTALL,
)
_WIRELESS_KEY_UCI_RE = re.compile(
    r"(uci\s+(?:-q\s+)?set\s+wireless\.[^\s=]+\.(?:key1|key)=)([^\n#;|]+)"
)
_ENROLLMENT_UCI_OPT_RE = re.compile(
    r"(option\s+enrollment_token\s+)([^\n#]+)"
)
_CUSTOM_OPT_KEY_RE = re.compile(
    r"(option\s+(?:key|mesh_key)\s+)([^\n#]+)"
)


def extract_operator_key(
    authorization: str | None = None,
    x_forge_api_key: str | None = None,
    query_api_key: str | None = None,
) -> str:
    if x_forge_api_key and x_forge_api_key.strip():
        return x_forge_api_key.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    if query_api_key and query_api_key.strip():
        return query_api_key.strip()
    return ""


def check_operator_key(provided: str) -> None:
    expected = settings.effective_operator_api_key
    if expected:
        if not provided or not secrets.compare_digest(expected, provided):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing operator API key.",
                headers={"WWW-Authenticate": "Bearer"},
            )
    elif settings.require_operator_auth:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Operator API authentication is required. Set FORGE_OPERATOR_API_KEY.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_operator_auth(
    authorization: Annotated[str | None, Header()] = None,
    x_forge_api_key: Annotated[str | None, Header(alias="X-Forge-API-Key")] = None,
) -> None:
    check_operator_key(extract_operator_key(authorization, x_forge_api_key))


def require_operator_auth_or_query(
    authorization: Annotated[str | None, Header()] = None,
    x_forge_api_key: Annotated[str | None, Header(alias="X-Forge-API-Key")] = None,
    api_key: Annotated[str | None, Query()] = None,
) -> None:
    check_operator_key(extract_operator_key(authorization, x_forge_api_key, api_key))


async def verify_ws_operator_auth(websocket: WebSocket) -> bool:
    provided = extract_operator_key(
        authorization=websocket.headers.get("authorization"),
        x_forge_api_key=websocket.headers.get("x-forge-api-key"),
        query_api_key=websocket.query_params.get("api_key"),
    )
    try:
        check_operator_key(provided)
        return True
    except HTTPException:
        await websocket.close(code=1008)
        return False


def sanitize_uci_for_shadow_build(script: str | None) -> str | None:
    """Replace fleet passwords, PSKs, SSH keys, and tokens with disposable test values."""
    if not script:
        return script

    def _replace_passwd(match: re.Match[str]) -> str:
        user = match.group(1)
        return f"printf '%s\\n%s\\n' 'qemu-disposable-pass' 'qemu-disposable-pass' | passwd {user}"

    def _replace_wireless_key(match: re.Match[str]) -> str:
        prefix, raw_val = match.group(1), match.group(2).strip()
        if ".key=" in prefix and raw_val in ("'1'", "1", '"1"'):
            return match.group(0)
        return f"{prefix}'qemu-disposable-key'"

    sanitized = _PASSWD_PIPE_RE.sub(_replace_passwd, script)
    sanitized = _SSH_HEREDOC_SIMPLE_RE.sub("# sanitized authorized_keys omitted for remote shadow build", sanitized)
    sanitized = _SSH_HEREDOC_RE.sub("# sanitized ssh setup omitted for remote shadow build", sanitized)
    sanitized = _WIRELESS_KEY_UCI_RE.sub(_replace_wireless_key, sanitized)
    sanitized = _ENROLLMENT_UCI_OPT_RE.sub(r"\1'qemu-disposable-token'", sanitized)
    sanitized = _CUSTOM_OPT_KEY_RE.sub(r"\1'qemu-disposable-key'", sanitized)
    return sanitized


def extract_enrollment_token_from_uci(script: str | None) -> str | None:
    """Extract the real enrollment token locally from a generated or custom UCI script."""
    if not script:
        return None
    match = _ENROLLMENT_UCI_OPT_RE.search(script)
    if not match:
        return None
    raw_val = match.group(2).strip()
    if not raw_val:
        return None
    try:
        parsed = shlex.split(raw_val)
        token = parsed[0] if parsed else ""
    except ValueError:
        token = raw_val.strip("'\"")
    if not token or token == "qemu-disposable-token":
        return None
    return token
