from __future__ import annotations

import re
from typing import Any

from app.schemas.builder import PackageMeta
from app.schemas.enums import PackageManagerType

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)")
_OPKG_CONSTRAINT_RE = re.compile(r"\s*\([^)]*\)")
_APK_QUALIFIER_RE = re.compile(r"[=<>~].*$")


def detect_package_manager(openwrt_version: str) -> PackageManagerType:
    """Detect whether an OpenWrt release uses apk (25.12+/SNAPSHOT) or opkg (24.10 and older)."""
    normalized = openwrt_version.strip().upper()
    if not normalized or "SNAPSHOT" in normalized or "MAIN" in normalized:
        return PackageManagerType.APK

    match = _VERSION_RE.match(normalized)
    if match:
        major, minor = int(match.group(1)), int(match.group(2))
        if (major, minor) >= (25, 12):
            return PackageManagerType.APK
    return PackageManagerType.OPKG


def _clean_opkg_list(raw: str) -> list[str]:
    items: list[str] = []
    for part in raw.split(","):
        cleaned = _OPKG_CONSTRAINT_RE.sub("", part).strip()
        if cleaned and not cleaned.startswith("libc") or cleaned == "libc":
            items.append(cleaned)
    return items


def parse_opkg_packages(text: str) -> dict[str, PackageMeta]:
    """Parse OpenWrt 24.10 (and earlier) opkg Packages index stanzas."""
    packages: dict[str, PackageMeta] = {}
    stanzas = re.split(r"\r?\n\r?\n+", text.strip())

    for stanza in stanzas:
        if not stanza.strip():
            continue
        fields: dict[str, str] = {}
        current_key: str | None = None
        for line in stanza.splitlines():
            if line.startswith((" ", "\t")) and current_key:
                fields[current_key] = f"{fields[current_key]}\n{line.strip()}"
            elif ":" in line:
                key, value = line.split(":", 1)
                current_key = key.strip()
                fields[current_key] = value.strip()

        name = fields.get("Package")
        if not name:
            continue

        installed_size: int | None = None
        raw_size = fields.get("Installed-Size") or fields.get("Size")
        if raw_size and raw_size.isdigit():
            installed_size = int(raw_size)

        packages[name] = PackageMeta(
            name=name,
            version=fields.get("Version", ""),
            depends=_clean_opkg_list(fields.get("Depends", "")),
            provides=_clean_opkg_list(fields.get("Provides", "")),
            conflicts=_clean_opkg_list(fields.get("Conflicts", "")),
            installed_size_bytes=installed_size,
            description=fields.get("Description", ""),
            section=fields.get("Section", ""),
        )

    return packages


def _strip_apk_token(token: str) -> str:
    return _APK_QUALIFIER_RE.sub("", token).strip()


def parse_apk_index(text: str) -> dict[str, PackageMeta]:
    """Parse OpenWrt 25.12+ APKINDEX text stanzas (extracting !pkg conflicts from D:)."""
    packages: dict[str, PackageMeta] = {}
    stanzas = re.split(r"\r?\n\r?\n+", text.strip())

    for stanza in stanzas:
        if not stanza.strip():
            continue
        fields: dict[str, str] = {}
        for line in stanza.splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                fields[key.strip()] = value.strip()

        name = fields.get("P")
        if not name:
            continue

        depends: list[str] = []
        conflicts: list[str] = []
        for token in fields.get("D", "").split():
            if token.startswith("!"):
                conflict_name = _strip_apk_token(token[1:])
                if conflict_name:
                    conflicts.append(conflict_name)
            else:
                dep_name = _strip_apk_token(token)
                if dep_name and not dep_name.startswith("so:"):
                    depends.append(dep_name)

        provides: list[str] = []
        for token in fields.get("p", "").split():
            prov_name = _strip_apk_token(token)
            if prov_name and not prov_name.startswith(("so:", "cmd:")):
                provides.append(prov_name)

        installed_size: int | None = None
        raw_size = fields.get("I") or fields.get("S")
        if raw_size and raw_size.isdigit():
            installed_size = int(raw_size)

        packages[name] = PackageMeta(
            name=name,
            version=fields.get("V", ""),
            depends=depends,
            provides=provides,
            conflicts=conflicts,
            installed_size_bytes=installed_size,
            description=fields.get("T", ""),
        )

    return packages


def parse_asu_package_json(data: dict[str, Any]) -> dict[str, PackageMeta]:
    """Parse minimal ASU index.json ({'packages': {'name': 'version'}}) into PackageMeta map."""
    raw_packages = data.get("packages", {})
    if not isinstance(raw_packages, dict):
        return {}
    return {
        str(name): PackageMeta(name=str(name), version=str(version))
        for name, version in raw_packages.items()
    }
