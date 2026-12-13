# OpenWrt Forge review of Gemini’s latest changes

**Verdict — keep the changes and hold bulk deployment.** The strongest decisions are consolidating package selection, validating inputs before rendering scripts, handling empty firmware results, and making failures visible. The largest gap is between what Forge previews, what it sends to the build service, and what it can prove ran on the device.

I reviewed the [35-file change](https://github.com/teromee/openwrt-forge/compare/9809fa5...5d7966c) from `9809fa5` to `5d7966c`, including the rewritten [handoff](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/HANDOFF.md) and [README](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/README.md). Source links point to the reviewed revision on GitHub. This report covers the changes and the most important outstanding deployment issues.

## Recent changes, in priority order

### 1. High · The new offline catalog exposes a profile selection bug

**17 of 22 records produce IDs absent from OpenWrt's profile list** for the release and target on each record. I compared the parsed seed records and the wizard's naming rules with official `profiles.json` files. The wizard checks only for a nonempty value. The same Archer C7 v5 gets the valid `tplink_archer-c7-v5` from Quick Picks and the invalid `tp-link_archer-c7-v5` from search. This measures identifier mismatches. The hardware may be supported under a different key.

**Fix** — keep the offline catalog. Add reviewed profile mappings with the release, target, subtarget, revision and installation layout. Return the canonical ID through the API, preserve it through cache updates, and validate it again when queuing a build. Use the new metadata lookup for the selected release. If several layouts match, require a choice. Offline, allow browsing and distinguish unverified selections. A test should require search and Quick Picks to agree for every shared device.

[22-device audit with official sources and candidate IDs](Codex%20code%20review%20audit%20with%20solutions%2020261213T095143Z.md) · [Quick Picks](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/components/SimpleWizard.tsx#L89) · [search](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/components/SimpleWizard.tsx#L310) · [parser](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/toh_sync.py#L160) · [metadata service](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/asu_client.py#L156)

### 2. High · The resolver now approves contradictory package instructions

The shared BATMAN-adv helper is worth keeping. The new fallback for explicit removals interacts badly with it. On a mesh node, keeping BATMAN-adv checked and entering `-batctl-full` removes the manual addition, then the helper adds it back. With `base-files` and `wpad-basic-mbedtls` as defaults I reproduced **`can_build=true` with both `batctl-full` and `-batctl-full`**. QEMU would subsequently expect the package to be both present and absent.

When no defaults are supplied, both mesh exclusions appear. Providing just `base-files` drops both. The UI uses the same ten defaults across boards. The resolver also subtracts estimated sizes for removals whose presence is unknown.

**Fix** — merge presets, feature requirements and explicit overrides once in the backend. Block conflicting requests with a clear choice to disable BATMAN-adv or retain its packages. Derive actual defaults from the target and device metadata, distinguish unknown from complete defaults, and credit only known removals. Test the API, UI and MCP with absent, partial and complete defaults. Assert that positive and negative package sets never intersect.

[Advanced input](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/components/AdvancedBuilder.tsx#L145) · [shared helper](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/api/client.ts#L286) · [resolver](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/conflict_resolver.py#L244) · [defaults](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/types/forge.ts#L428) · [QEMU expectations](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/qemu_orchestrator.py#L390)

### 3. High · The new uplink check leaves site boundaries and cycles open

The validator rejects a missing device and a direct self-link. It accepted a device in another site and a two-device cycle in an isolated database. Existing template assignment also checks existence without matching the device's site. During enrollment, the submitted site supplies the token check while the existing device lookup is global by MAC. The earlier review reproduced wrong-site secret issuance for a device awaiting adoption.

**Fix** — use a common ownership check on inform, adoption, update and push. Bind initial enrollment to the intended site and require the device secret for subsequent updates. Permit only explicitly shared or same-site templates. Walk the proposed uplink chain with a visited set before committing. Add tests for two sites, an existing device during adoption, a three-node cycle and a valid reparenting. Rejections must leave state and secrets unchanged.

[Uplink validator](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/routers/controller.py#L70) · [enrollment](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/routers/controller.py#L108) · [secret issuance](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/routers/controller.py#L214) · [assignment](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/routers/controller.py#L394)

### 4. Medium · Preview cleanup improved, but broken images can now fail silently

I ran the same truncated gzip fixture on both revisions. The previous runner returned `error` with a decompression message. The new worker lets `EOFError` escape, then the status reader reports `stopped` with no error. The lock and per-preview temporary directory are good changes. A separate existing race remains in the API. With mocked services I set the preview to stopped while the image was being prepared. The API still called the runner and changed the state back to booting.

**Fix** — handle gzip and decompression errors, record unexpected task failures, preserve cancellation and clean up child processes. Give each preview a request ID, invalidate it on Stop and check ownership before launch and each state update. Test a corrupt image, Stop during download and a replacement preview arriving before an older request completes.

[Status](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/docker/qemu-runner/runner.py#L297) · [lock](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/docker/qemu-runner/runner.py#L345) · [exception handler](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/docker/qemu-runner/runner.py#L523) · [API preparation](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/qemu_orchestrator.py#L214)

### 5. Medium · Input validation improved, but two tests give false assurance

Keep the username, radio, service and SSH delimiter checks and shell quoting. The agent now handles quotes and backslashes. I found that a tab or another raw control character still produces invalid JSON. The new test checks only that `json_esc()` occurs in the script. It also asserts the exact creation of a second UID 0 login. That account receives the root password and wildcard rpcd access.

**Fix** — use OpenWrt's JSON serialization library where available, or handle all JSON control characters. Parse actual inform and acknowledgment payloads in tests. Default to one privileged login. If a separate administrator is required, give it explicit permissions and a distinct identity. Test the effective permissions.

[Validation](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/schemas/builds.py#L94) · [agent](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/agent/forge-agent.sh#L18) · [administrator](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/agent/99-forge-bootstrap.sh.j2#L11) · [test](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/tests/test_uci_generator.py#L122)

## Earlier issues that still block real fleets

### Configuration delivery fails before apply

The [compiler](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/config_compiler.py#L87) hashes a batch ending in one newline. The [agent](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/agent/forge-agent.sh#L101) writes the output of OpenWrt's `jsonfilter` directly to disk. Both 24.10.5 and 25.12.0 turned a valid 113-byte batch into 114 bytes. With checksum verification active the agent rejects it. The [controller test](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/tests/test_phase4_controller.py#L142) hashes the Python string and simulates the acknowledgment.

**Tested fix for the current compiler contract** — decode as text, require a nonempty result and restore exactly one trailing newline before verifying the digest. In a standalone check on both releases this matched the original and rejected a changed hostname.

```sh
batch=$(printf '%s' "$cfg_json" | jsonfilter -e '@.uci_batch') || return 1
[ -n "$batch" ] || return 1
printf '%s\n' "$batch" > /tmp/forge.batch || return 1
```

Require the digest and verifier, then verify before applying. Add an integration test that runs the actual shell pull path with a stubbed apply operation. The [rollback timer](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/agent/forge-agent.sh#L74) counts sleep time alone. Nine five-second network timeouts plus sleeps can take roughly 90 seconds. Use a monotonic deadline, verify restoration, and suspend a failed revision until explicitly retried or superseded.

### Management and remote build paths expose secrets

Compose publishes management ports on all interfaces by default. Network reachability depends on the host. Operator routes lack an authentication boundary, site and build reads include sensitive fields, and browser storage receives the full draft. I also confirmed with an intercepted request that previewing an uncached local build sends the full defaults script to the configured remote build service. Local ImageBuilder execution is still planned.

**Fix** — bind management services to loopback by default, authenticate operators, separate device ingress with authenticated transport, and omit secrets from normal API, MCP and browser persistence. Block unsupported local jobs and remote fallback in the API. Build generic images with disposable test values and provision real credentials locally per device. Test that local preview and verification make zero remote build requests.

[Compose](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/docker-compose.yml#L7) · [site response](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/schemas/sites.py#L32) · [build response](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/schemas/builds.py#L176) · [browser](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/App.tsx#L109) · [remote payload](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/qemu_orchestrator.py#L303)

### A role change can reuse the previous device's settings

Simple mode stores disabled services. Advanced mode changes the role alone. A router can inherit an AP's disabled firewall or DHCP services. Generating a script from settings also stores it as a custom override that takes precedence over later edits. On first boot the template enables both radios without clearing stock interfaces, which can leave a default open SSID active on affected images.

**Fix** — derive services from the current role plus explicit overrides. Keep generated previews separate from user-authored scripts, show which script will be submitted, and flag stale overrides. Enable only configured radios and verify the final SSIDs, security, DHCP and firewall state. Add an AP-to-router test that switches modes, changes credentials and inspects the submitted script.

[Simple role](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/components/SimpleWizard.tsx#L448) · [Advanced role](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/components/AdvancedBuilder.tsx#L380) · [generated override](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/components/AdvancedBuilder.tsx#L201) · [submission](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/api/client.ts#L318) · [radios](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/agent/99-forge-bootstrap.sh.j2#L109)

## What to keep and how to finish it

The new diagrams and sequence descriptions make the system easier to follow. Replace the blanket [production readiness claim](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/HANDOFF.md#L3) with evidence for each feature. The following changes would bring the documentation and behavior into agreement.

| Change worth keeping | Gap and recommended follow-up |
|---|---|
| [Empty artifact failure](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/build_orchestrator.py#L454) | Require a matching expected digest before labeling firmware verified. [Main downloads](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/build_orchestrator.py#L436) accept an absent hash and [shadow downloads](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/qemu_orchestrator.py#L350) skip comparison. Show the exact image type before deployment if filtering fell back. |
| [Package parsing regression test](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/tests/test_pkg_index.py#L66) | The [resolve route](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/routers/builder.py#L45) and [build path](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/build_orchestrator.py#L153) omit the index. Connect one versioned index to both or label results as estimates based on built-in rules. |
| [Profile lookup](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/mcp-server/server.py#L111) | Full targets now route correctly. Whitespace and slash-only targets raised IndexError, and bare x86 yielded x86/generic. Require two valid components or offer available subtargets. Honor the configured [downloads mirror](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/config.py#L20) in the profile service. |
| [UI action errors](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/components/BuildHistory.tsx#L85) and [clipboard fallback](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/utils/clipboard.ts#L1) | Surface failed copies and clear stale resolution results on [failed refresh](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/components/AdvancedBuilder.tsx#L125). Confirm site deletion with affected device counts. The [event relationship](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/db/models.py#L120) can erase history despite the [append-only description](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/HANDOFF.md#L260). Retain events with a detached device reference. |
| [SQLite settings](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/db/session.py#L13) and shutdown cleanup | The effective busy timeout in my check was 5,000 ms. The PRAGMA replaces the 15-second connection setting. Choose one value and test concurrent enrollments. |
| [Size reporting](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/services/uci_generator.py#L63) | The [handoff](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/HANDOFF.md#L271) calls the 20,480-byte cap enforced. Validate the final UTF-8 byte length for both custom and generated ASU submissions on the server. Test exactly at and one byte above the cap. |

Two small README corrections are also worthwhile. The [dev script](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/package.json#L7) uses port 3000, while the [instructions](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/README.md#L202) say 5173. The [KVM claim](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/README.md#L100) requires device access inside the runner. The supplied Compose file does not map the host KVM device.

## Where bulk provisioning and hardware testing fit

1. **Make the build reproducible.** Save a manifest with release revision, target, exact profile, package versions, configuration template revision and artifact digest. Reuse a credential-free base image for identical hardware and roles. Track device identity, hostname, management IP and enrollment separately. Reject duplicate assignments before starting a batch.
2. **Require evidence for every test result.** QEMU is useful for generic package and startup checks. The [service check](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/docker/qemu-runner/runner.py#L156) passed with empty service output and the agent marked present. The [HTTP probe](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/docker/qemu-runner/runner.py#L247) accepts even 404 or 500. Report missing data as inconclusive and verify the expected LuCI response. Record which packages were filtered from the shadow image.
3. **Start physical testing with one known board revision.** The [HIL tools](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/mcp-server/server.py#L281) still return pending status. Implement named, allowlisted diagnostics at the bridge and exclusive bench ownership. Compare a known-good OpenWrt release and a candidate on the same hardware with the same configuration. Keep sanitized serial logs, revision, image hash, test results and a minimal reproduction. Repeat failures on a stock image to distinguish upstream regressions from Forge configuration errors.
4. **Roll out one device first.** Verify management access, DHCP, expected SSIDs, adoption, config acknowledgment and recovery. Pause on the first failed or inconclusive required check. Test persistence separately because a RAM-only trial cannot establish what survives an installed reboot.

## Verification and limits

All **48 backend tests passed** with one dependency deprecation warning. Ruff, the TypeScript/Vite production build, shell syntax checks for all five generated roles and Git diff whitespace checks passed. Additional checks used official OpenWrt metadata, OpenWrt 24.10.5 and 25.12.0 jsonfilter binaries, temporary databases, intercepted HTTP requests and a deliberately truncated local gzip file. No firmware was submitted to ASU, no VM or physical router was booted, and I did not run an interactive browser test. The proposed fixes are review recommendations. No repository source files were changed.
