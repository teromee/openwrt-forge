from __future__ import annotations

from app.schemas.builder import (
    FlashEstimate,
    HardConflict,
    PackageConflictRemoval,
    PackageMeta,
    PackageResolveRequest,
    PackageResolveResponse,
)
from app.schemas.presets import ROLE_PRESETS
from app.services.pkg_index import detect_package_manager

# Curated OpenWrt mutual-exclusion groups that catch implicit provider/file collisions
# across both opkg (24.10) and apk (25.12+) releases.
MUTUAL_EXCLUSION_GROUPS: dict[str, set[str]] = {
    "wpad": {
        "wpad-basic",
        "wpad-basic-mbedtls",
        "wpad-basic-wolfssl",
        "wpad-basic-openssl",
        "wpad-mbedtls",
        "wpad-wolfssl",
        "wpad-openssl",
        "wpad-mesh-mbedtls",
        "wpad-mesh-wolfssl",
        "wpad-mesh-openssl",
        "wpad-mini",
    },
    "dnsmasq": {
        "dnsmasq",
        "dnsmasq-dhcpv6",
        "dnsmasq-full",
    },
    "firewall": {
        "firewall4",
        "firewall",
    },
    "batctl": {
        "batctl-tiny",
        "batctl-default",
        "batctl-full",
    },
    "ip": {
        "ip-tiny",
        "ip-full",
    },
    "iw": {
        "iw",
        "iw-full",
    },
    "tcpdump": {
        "tcpdump-mini",
        "tcpdump",
    },
    "luci-ssl": {
        "luci-ssl",
        "luci-ssl-openssl",
    },
}

# Virtual providers that are generic ABI/shared capabilities rather than mutual exclusions.
_IGNORED_SHARED_PROVIDERS: set[str] = {
    "libc",
    "libgcc",
    "kernel",
    "kmod-crypto-hash",
}

# Fallback installed-size estimates (in KB) when package index metadata is unavailable.
FALLBACK_PACKAGE_SIZE_KB: dict[str, int] = {
    "luci": 1100,
    "luci-ssl": 120,
    "luci-app-sqm": 45,
    "sqm-scripts": 35,
    "curl": 280,
    "ca-bundle": 220,
    "wpad-basic-mbedtls": 420,
    "wpad-mbedtls": 680,
    "wpad-mesh-mbedtls": 760,
    "usteer": 95,
    "kmod-batman-adv": 240,
    "batctl-full": 110,
    "dnsmasq": 190,
    "dnsmasq-full": 340,
    "firewall4": 120,
    "firewall": 150,
    "hostapd-utils": 40,
}

DEFAULT_UNKNOWN_PACKAGE_KB = 64


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


class ConflictResolver:
    """Deterministic OpenWrt package conflict resolver and flash footprint estimator."""

    @staticmethod
    def find_conflict_reason(
        pkg_a: str,
        pkg_b: str,
        pkg_index: dict[str, PackageMeta] | None = None,
    ) -> str | None:
        if pkg_a == pkg_b:
            return None

        # 1. Curated mutual-exclusion groups
        for group_name, members in MUTUAL_EXCLUSION_GROUPS.items():
            if pkg_a in members and pkg_b in members:
                return f"Mutual exclusion group '{group_name}'"

        if not pkg_index:
            return None

        meta_a = pkg_index.get(pkg_a)
        meta_b = pkg_index.get(pkg_b)

        # 2. Explicit Conflicts metadata from package index (opkg Conflicts: or apk !pkg)
        if meta_a and pkg_b in meta_a.conflicts:
            return f"Package '{pkg_a}' explicitly conflicts with '{pkg_b}'"
        if meta_b and pkg_a in meta_b.conflicts:
            return f"Package '{pkg_b}' explicitly conflicts with '{pkg_a}'"

        # Also check conflict against a virtual provider
        if meta_a and meta_b:
            for prov in meta_b.provides:
                if prov in meta_a.conflicts:
                    return f"Package '{pkg_a}' conflicts with virtual provider '{prov}' (provided by '{pkg_b}')"
            for prov in meta_a.provides:
                if prov in meta_b.conflicts:
                    return f"Package '{pkg_b}' conflicts with virtual provider '{prov}' (provided by '{pkg_a}')"

            # 3. Shared virtual Provides overlap (excluding generic runtime providers)
            shared_provides = (set(meta_a.provides) & set(meta_b.provides)) - _IGNORED_SHARED_PROVIDERS
            if shared_provides:
                prov_list = ", ".join(sorted(shared_provides))
                return f"Both packages provide virtual capability '{prov_list}'"

        return None

    @staticmethod
    def _estimate_pkg_kb(pkg: str, pkg_index: dict[str, PackageMeta] | None) -> int:
        if pkg_index and pkg in pkg_index and pkg_index[pkg].installed_size_bytes is not None:
            return max(1, round(pkg_index[pkg].installed_size_bytes / 1024))
        return FALLBACK_PACKAGE_SIZE_KB.get(pkg, DEFAULT_UNKNOWN_PACKAGE_KB)

    def resolve(
        self,
        req: PackageResolveRequest,
        pkg_index: dict[str, PackageMeta] | None = None,
    ) -> PackageResolveResponse:
        package_manager = detect_package_manager(req.openwrt_version)
        defaults = _dedupe_preserve_order([p.strip() for p in req.profile_default_packages if p.strip()])
        if not defaults:
            completeness = "unknown"
        elif req.defaults_completeness is not None:
            completeness = req.defaults_completeness
        else:
            completeness = "partial"

        role_adds: list[str] = []
        role_removes: list[str] = []
        disabled_services: list[str] = []

        if req.role and req.role in ROLE_PRESETS:
            preset = ROLE_PRESETS[req.role]
            role_adds = list(preset.add_packages)
            role_removes = list(preset.remove_packages)
            disabled_services = list(preset.disabled_services)

        # Expand backend feature requirements (single source of truth across UI, API, and MCP)
        feature_adds: dict[str, str] = {}
        if req.use_batman_adv and (
            req.role is None or req.role.value in ("mesh_node", "mesh_router")
        ):
            feature_adds["kmod-batman-adv"] = "BATMAN-adv"
            feature_adds["batctl-full"] = "BATMAN-adv"

        # Normalize user add_packages (supporting '-pkg' shorthand) and remove_packages
        user_adds_raw: list[str] = []
        user_removes_raw: list[str] = [p.lstrip("-").strip() for p in req.remove_packages if p.strip()]
        for raw in req.add_packages:
            cleaned = raw.strip()
            if not cleaned:
                continue
            if cleaned.startswith("-"):
                rem = cleaned[1:].strip()
                if rem:
                    user_removes_raw.append(rem)
            else:
                user_adds_raw.append(cleaned)

        user_adds = _dedupe_preserve_order(user_adds_raw)
        user_removes = _dedupe_preserve_order(user_removes_raw)
        user_add_set = set(user_adds)
        user_remove_set = set(user_removes)

        # Detect direct contradictions (both +pkg and -pkg, or active feature vs -pkg)
        hard_conflicts: list[HardConflict] = []
        contradicted_pkgs: set[str] = set()
        for pkg in user_adds:
            if pkg in user_remove_set:
                contradicted_pkgs.add(pkg)
                is_batman = pkg in ("kmod-batman-adv", "batctl-full")
                reason = (
                    f"Package '{pkg}' was requested in both additions and removals. "
                    "Disable BATMAN-adv or retain its packages."
                    if is_batman
                    else f"Package '{pkg}' was requested in both additions and removals."
                )
                hard_conflicts.append(
                    HardConflict(
                        package_a=pkg,
                        package_b=f"-{pkg}",
                        reason=reason,
                        options=(
                            ["Disable BATMAN-adv", f"Retain {pkg}"]
                            if is_batman
                            else [f"Keep {pkg}", f"Remove {pkg}"]
                        ),
                    )
                )

        for pkg, feature_name in feature_adds.items():
            if pkg in user_remove_set and pkg not in contradicted_pkgs:
                contradicted_pkgs.add(pkg)
                hard_conflicts.append(
                    HardConflict(
                        package_a=pkg,
                        package_b=f"-{pkg}",
                        reason=(
                            f"Package '{pkg}' is required while {feature_name} is enabled, "
                            f"but '-{pkg}' was explicitly requested for removal."
                        ),
                        options=[f"Disable {feature_name}", f"Retain {pkg}"],
                    )
                )

        # Merge role + feature requirements + user intent once (never emit contradicted pkg as positive)
        effective_requested = _dedupe_preserve_order(
            [p for p in role_adds if p not in user_remove_set and p not in contradicted_pkgs]
            + [
                p
                for p in feature_adds
                if p not in user_remove_set and p not in contradicted_pkgs
            ]
            + [p for p in user_adds if p not in user_remove_set and p not in contradicted_pkgs]
        )
        effective_explicit_removes = _dedupe_preserve_order(
            [p for p in role_removes if p not in user_add_set and p not in feature_adds]
            + [p for p in user_removes if p not in user_add_set and p not in feature_adds]
        )
        explicit_remove_set = set(effective_explicit_removes)

        # Step 1: Detect Hard Conflicts among mutually exclusive requested packages
        for idx, pkg_a in enumerate(effective_requested):
            for pkg_b in effective_requested[idx + 1 :]:
                reason = self.find_conflict_reason(pkg_a, pkg_b, pkg_index)
                if reason:
                    hard_conflicts.append(
                        HardConflict(
                            package_a=pkg_a,
                            package_b=pkg_b,
                            reason=reason,
                            options=[
                                f"Keep {pkg_a}, remove {pkg_b}",
                                f"Keep {pkg_b}, remove {pkg_a}",
                            ],
                        )
                    )

        # Step 2: Evaluate profile defaults against requested packages and explicit removals
        keeping: list[str] = []
        removing_due_to_conflict: list[PackageConflictRemoval] = []
        explicitly_removed: list[str] = []

        for default_pkg in defaults:
            conflict_found: PackageConflictRemoval | None = None
            for req_pkg in effective_requested:
                reason = self.find_conflict_reason(default_pkg, req_pkg, pkg_index)
                if reason:
                    conflict_found = PackageConflictRemoval(
                        removed_package=default_pkg,
                        replaced_by=req_pkg,
                        reason=f"Removed {default_pkg} because it conflicts with {req_pkg} ({reason})",
                    )
                    break

            if conflict_found:
                removing_due_to_conflict.append(conflict_found)
            elif default_pkg in explicit_remove_set or default_pkg in user_remove_set:
                explicitly_removed.append(default_pkg)
            else:
                keeping.append(default_pkg)

        keeping_set = set(keeping)
        already_removed = {c.removed_package for c in removing_due_to_conflict} | set(
            explicitly_removed
        )

        # Step 3: Determine newly added packages (excluding anything already kept)
        adding = [p for p in effective_requested if p not in keeping_set]
        positive_set = keeping_set | set(adding)

        # When defaults are unknown or partial, preserve role + user removals so ASU removes them;
        # when defaults are complete from profile metadata, emit removals from defaults + user_removes.
        fallback_removes = (
            effective_explicit_removes
            if completeness in ("unknown", "partial")
            else [p for p in user_removes if p not in positive_set]
        )
        for rem_pkg in fallback_removes:
            if rem_pkg and rem_pkg not in already_removed and rem_pkg not in positive_set:
                explicitly_removed.append(rem_pkg)
                already_removed.add(rem_pkg)

        removed_set = already_removed

        # Step 4: Resolve transitive dependencies from pkg_index (if provided)
        auto_dependencies: list[str] = []
        if pkg_index:
            active_set = set(positive_set)
            queue = list(adding)
            visited: set[str] = set(active_set)
            while queue:
                current = queue.pop(0)
                meta = pkg_index.get(current)
                if not meta:
                    continue
                for dep in meta.depends:
                    if dep in visited or dep in removed_set or dep in _IGNORED_SHARED_PROVIDERS:
                        continue
                    # Do not pull a dependency that conflicts with kept/added packages
                    if any(self.find_conflict_reason(dep, existing, pkg_index) for existing in active_set):
                        continue
                    visited.add(dep)
                    active_set.add(dep)
                    auto_dependencies.append(dep)
                    queue.append(dep)

        positive_all = positive_set | set(auto_dependencies)

        # Step 5: Assemble final ASU / ImageBuilder package argument list (guarantee disjoint +/-)
        removed_for_asu = _dedupe_preserve_order(
            [c.removed_package for c in removing_due_to_conflict if c.removed_package not in positive_all]
            + [p for p in explicitly_removed if p not in positive_all]
        )
        if req.diff_packages:
            final_asu_packages = _dedupe_preserve_order(
                adding + [f"-{pkg}" for pkg in removed_for_asu]
            )
        else:
            final_asu_packages = _dedupe_preserve_order(keeping + adding)

        pos_final = {p for p in final_asu_packages if not p.startswith("-")}
        neg_final = {p[1:] for p in final_asu_packages if p.startswith("-")}
        assert pos_final.isdisjoint(neg_final), "Positive and negative ASU packages must not intersect"

        # Step 6: Compute flash footprint estimate & warnings (credit only known defaults removed)
        known_defaults_set = set(defaults)
        estimated_added_kb = sum(
            self._estimate_pkg_kb(pkg, pkg_index) for pkg in (adding + auto_dependencies)
        )
        estimated_removed_kb = sum(
            self._estimate_pkg_kb(pkg, pkg_index)
            for pkg in removed_for_asu
            if pkg in known_defaults_set
        )
        net_delta_kb = estimated_added_kb - estimated_removed_kb

        flash_warnings: list[str] = []
        if req.device_flash_mb is not None:
            if req.device_flash_mb <= 4:
                flash_warnings.append(
                    f"Device has only {req.device_flash_mb:g} MB flash; modern OpenWrt images with LuCI will not fit."
                )
            elif req.device_flash_mb <= 8:
                flash_warnings.append(
                    f"Constrained {req.device_flash_mb:g} MB flash device; consider omitting LuCI or heavy packages."
                )
                if net_delta_kb > 1536:
                    flash_warnings.append(
                        f"Estimated net package delta (+{net_delta_kb} KB) may exceed available space on an 8 MB flash layout."
                    )
            elif req.device_flash_mb <= 16 and net_delta_kb > 6144:
                flash_warnings.append(
                    f"Estimated net package delta (+{net_delta_kb} KB) is large for a 16 MB flash device."
                )

        flash_estimate = FlashEstimate(
            estimated_added_kb=estimated_added_kb,
            estimated_removed_kb=estimated_removed_kb,
            net_delta_kb=net_delta_kb,
            device_flash_mb=req.device_flash_mb,
            warnings=flash_warnings,
        )

        has_index = bool(pkg_index)
        resolution_source = "versioned_index" if has_index else "builtin_rules_estimate"
        resolution_note = (
            f"Resolved with cached OpenWrt {req.openwrt_version} package index ({len(pkg_index or {})} packages)."
            if has_index
            else f"No cached OpenWrt {req.openwrt_version} package index; dependencies and sizes are estimates from built-in rules."
        )

        return PackageResolveResponse(
            openwrt_version=req.openwrt_version,
            package_manager=package_manager,
            role=req.role,
            defaults_completeness=completeness,
            resolution_source=resolution_source,
            resolution_note=resolution_note,
            keeping=keeping,
            adding=adding,
            auto_dependencies=auto_dependencies,
            removing_due_to_conflict=removing_due_to_conflict,
            explicitly_removed=explicitly_removed,
            hard_conflicts=hard_conflicts,
            disabled_services=disabled_services,
            final_asu_packages=final_asu_packages,
            flash_estimate=flash_estimate,
            can_build=len(hard_conflicts) == 0,
        )
