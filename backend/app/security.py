from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import shlex
from pathlib import Path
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


_ENC_PREFIX = "v1:"


def _load_at_rest_key(key_path: Path | None = None) -> bytes:
    env_key = os.environ.get("FORGE_SECRET_KEY", "").strip()
    if env_key:
        return hashlib.sha256(env_key.encode("utf-8")).digest()
    target = key_path or (settings.data_dir / ".secrets.key")
    if target.is_file():
        raw = target.read_bytes().strip()
        if len(raw) >= 32:
            return hashlib.sha256(raw).digest()
    target.parent.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_hex(32).encode("ascii")
    try:
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raw = target.read_bytes().strip()
        return hashlib.sha256(raw).digest()
    with os.fdopen(fd, "wb") as fh:
        fh.write(generated)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return hashlib.sha256(generated).digest()


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(
            enc_key,
            nonce + counter.to_bytes(4, "big"),
            hashlib.sha256,
        ).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt_secret_at_rest(plaintext: str, key_path: Path | None = None) -> str:
    """Encrypt a secret using versioned HMAC-SHA256 CTR + Encrypt-then-MAC (stdlib only)."""
    master = _load_at_rest_key(key_path)
    enc_key = hmac.new(master, b"forge-enc-v1", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"forge-mac-v1", hashlib.sha256).digest()
    nonce = os.urandom(16)
    data = plaintext.encode("utf-8")
    stream = _keystream(enc_key, nonce, len(data))
    ciphertext = bytes(a ^ b for a, b in zip(data, stream, strict=True))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return _ENC_PREFIX + base64.urlsafe_b64encode(nonce + tag + ciphertext).decode("ascii")


def decrypt_secret_at_rest(encoded: str, key_path: Path | None = None) -> str:
    """Verify MAC and decrypt a secret encrypted with encrypt_secret_at_rest."""
    if not encoded.startswith(_ENC_PREFIX):
        raise ValueError("Unsupported encrypted secret format.")
    blob = base64.urlsafe_b64decode(encoded[len(_ENC_PREFIX) :].encode("ascii"))
    if len(blob) < 48:
        raise ValueError("Encrypted secret payload is truncated.")
    nonce, tag, ciphertext = blob[:16], blob[16:48], blob[48:]
    master = _load_at_rest_key(key_path)
    enc_key = hmac.new(master, b"forge-enc-v1", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"forge-mac-v1", hashlib.sha256).digest()
    expected_tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Encrypted secret failed integrity check (wrong key or corrupted data).")
    stream = _keystream(enc_key, nonce, len(ciphertext))
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream, strict=True))
    return plaintext.decode("utf-8")
