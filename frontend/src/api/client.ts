import type {
  AdoptionEventRecord,
  AppSettings,
  AppSettingsUpdate,
  BuilderDraftState,
  BuildMode,
  ConfigTemplate,
  DeviceRecord,
  FirmwareBuild,
  FleetTopology,
  HealthStatus,
  HilBench,
  HilBenchCreate,
  HilBridgeStatus,
  HilRun,
  HilSocPreset,
  HilUartCommandResponse,
  PackageResolveRequest,
  PackageResolveResponse,
  ProfileLookupResponse,
  QemuPreviewStatus,
  QemuRun,
  ReleasesResponse,
  RolePreset,
  Site,
  SiteCreateResponse,
  SourceProbeResponse,
  TohSearchResponse,
  TohStatusResponse,
  TohSyncResult,
  UciGenerateResponse,
} from "../types/forge";

const OPERATOR_API_KEY_STORAGE_KEY = "openwrt_forge_operator_api_key";

export function getOperatorApiKey(): string {
  try {
    return window.sessionStorage.getItem(OPERATOR_API_KEY_STORAGE_KEY)?.trim() ?? "";
  } catch {
    return "";
  }
}

export function setOperatorApiKey(key: string): void {
  try {
    const cleaned = key.trim();
    if (cleaned) {
      window.sessionStorage.setItem(OPERATOR_API_KEY_STORAGE_KEY, cleaned);
    } else {
      window.sessionStorage.removeItem(OPERATOR_API_KEY_STORAGE_KEY);
    }
  } catch {
    // ignore storage errors
  }
}

function appendApiKey(url: string): string {
  const apiKey = getOperatorApiKey();
  if (!apiKey) return url;
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}api_key=${encodeURIComponent(apiKey)}`;
}

async function apiJson<T>(url: string, init?: RequestInit): Promise<T> {
  const apiKey = getOperatorApiKey();
  const res = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(apiKey ? { "X-Forge-API-Key": apiKey } : {}),
      ...(init?.headers ?? {}),
    },
  });
  if (!res.ok) {
    const text = await res.text();
    let detail = text;
    try {
      const parsed = JSON.parse(text) as { detail?: unknown };
      if (typeof parsed?.detail === "string" && parsed.detail) {
        detail = parsed.detail;
      }
    } catch {
      // keep raw text
    }
    if (res.status === 401) {
      throw new Error(
        detail
          ? `Operator API key required or invalid. Enter it in the sidebar Operator Auth box. (${detail})`
          : "Operator API key required or invalid. Enter it in the sidebar Operator Auth box."
      );
    }
    throw new Error(detail || `HTTP ${res.status}`);
  }
  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export function getHealth(): Promise<HealthStatus> {
  return apiJson<HealthStatus>("/api/v1/health");
}

export function getRoles(): Promise<RolePreset[]> {
  return apiJson<RolePreset[]>("/api/v1/builder/roles");
}

export function searchToh(query: string): Promise<TohSearchResponse> {
  const params = new URLSearchParams();
  if (query.trim()) params.set("q", query.trim());
  params.set("limit", "15");
  return apiJson<TohSearchResponse>(`/api/v1/toh/search?${params.toString()}`);
}

export function getTohStatus(): Promise<TohStatusResponse> {
  return apiJson<TohStatusResponse>("/api/v1/toh/status");
}

export function syncToh(forceFull = false): Promise<TohSyncResult> {
  const params = forceFull ? "?force_full=true" : "";
  return apiJson<TohSyncResult>(`/api/v1/toh/sync${params}`, { method: "POST" });
}

export function getAsuReleases(forceRefresh = false): Promise<ReleasesResponse> {
  const params = forceRefresh ? "?force_refresh=true" : "";
  return apiJson<ReleasesResponse>(`/api/v1/asu/releases${params}`);
}

export function resolveAsuProfile(opts: {
  version: string;
  target: string;
  profile?: string;
  brand?: string;
  model?: string;
  revision?: string;
  forceRefresh?: boolean;
}): Promise<ProfileLookupResponse> {
  const params = new URLSearchParams({
    version: opts.version,
    target: opts.target,
  });
  if (opts.profile) params.set("profile", opts.profile);
  if (opts.brand) params.set("brand", opts.brand);
  if (opts.model) params.set("model", opts.model);
  if (opts.revision) params.set("revision", opts.revision);
  if (opts.forceRefresh) params.set("force_refresh", "true");
  return apiJson<ProfileLookupResponse>(`/api/v1/asu/resolve-profile?${params.toString()}`);
}

export function resolvePackages(
  payload: PackageResolveRequest
): Promise<PackageResolveResponse> {
  return apiJson<PackageResolveResponse>("/api/v1/builder/resolve", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function buildUciPayload(draft: BuilderDraftState) {
  return {
    role: draft.role ?? "router",
    hostname: draft.hostname || "openwrt-forge-node",
    timezone: draft.timezone || "UTC",
    country_code: (draft.countryCode || "US").slice(0, 2).toUpperCase(),
    network: {
      lan_proto: draft.lanProto,
      lan_ip: draft.lanIp,
      lan_netmask: draft.lanNetmask,
      gateway: draft.gateway,
      dns: draft.lanDns || draft.gateway,
      wan_proto: draft.wanProto,
      vlans: draft.role === "smart_ap" ? draft.vlans : [],
    },
    wireless: draft.ssid
      ? [
          {
            radio: "radio0",
            ssid: draft.ssid,
            encryption: draft.wifiEncryption,
            key: draft.wifiEncryption === "none" ? "" : draft.wifiKey,
            network: "lan",
            isolate: draft.guestIsolate,
            fast_roaming: draft.fastRoaming,
          },
        ]
      : [],
    mesh:
      draft.role === "mesh_node" || draft.role === "mesh_router"
        ? {
            radio: "radio1",
            mesh_id: draft.meshId || "forge-mesh",
            mesh_key: draft.meshKey,
            use_batman_adv: draft.useBatmanAdv,
          }
        : null,
    adoption: {
      enabled: draft.adoptionEnabled,
      site_id: draft.adoptionEnabled ? draft.siteId : "",
      controller_url: draft.adoptionEnabled ? draft.controllerUrl : "",
      enrollment_token: draft.adoptionEnabled ? draft.enrollmentToken : "",
      auto_adopt: draft.adoptionEnabled ? draft.autoAdopt : false,
    },
    admin_username: draft.adminUsername || "root",
    admin_password: draft.adminPassword,
    root_password: draft.rootPassword || "",
    ssh_authorized_key: draft.sshAuthorizedKey,
    disabled_services: draft.disabledServicesOverride,
  };
}

export function generateUci(draft: BuilderDraftState): Promise<UciGenerateResponse> {
  return apiJson<UciGenerateResponse>("/api/v1/builder/generate-uci", {
    method: "POST",
    body: JSON.stringify(buildUciPayload(draft)),
  });
}

export function listSites(): Promise<Site[]> {
  return apiJson<Site[]>("/api/v1/sites");
}

export function createSite(payload: {
  name: string;
  timezone: string;
  country_code: string;
  controller_url: string;
  auto_adopt: boolean;
}): Promise<SiteCreateResponse> {
  return apiJson<SiteCreateResponse>("/api/v1/sites", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateSite(
  siteId: string,
  payload: Partial<{
    name: string;
    timezone: string;
    country_code: string;
    controller_url: string;
    auto_adopt: boolean;
  }>
): Promise<Site> {
  return apiJson<Site>(`/api/v1/sites/${encodeURIComponent(siteId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function rotateSiteToken(siteId: string): Promise<SiteCreateResponse> {
  return apiJson<SiteCreateResponse>(
    `/api/v1/sites/${encodeURIComponent(siteId)}/rotate-token`,
    { method: "POST" }
  );
}

export function getSiteEnrollmentToken(
  siteId: string
): Promise<{ site_id: string; name: string; enrollment_token: string }> {
  return apiJson<{ site_id: string; name: string; enrollment_token: string }>(
    `/api/v1/sites/${encodeURIComponent(siteId)}/enrollment-token`
  );
}

export function deleteSite(siteId: string): Promise<void> {
  return apiJson<void>(`/api/v1/sites/${encodeURIComponent(siteId)}`, { method: "DELETE" });
}

export function listDevices(siteId?: string): Promise<DeviceRecord[]> {
  const qs = siteId ? `?site_id=${encodeURIComponent(siteId)}` : "";
  return apiJson<DeviceRecord[]>(`/api/v1/devices${qs}`);
}

export function adoptDevice(
  deviceId: string,
  opts?: { role?: string; hostname?: string; template_id?: string | null }
): Promise<DeviceRecord> {
  return apiJson<DeviceRecord>(`/api/v1/devices/${encodeURIComponent(deviceId)}/adopt`, {
    method: "POST",
    body: JSON.stringify(opts ?? {}),
  });
}

export function updateDevice(
  deviceId: string,
  payload: {
    hostname?: string;
    role?: string;
    template_id?: string | null;
    clear_template?: boolean;
    uplink_device_id?: string | null;
    uplink_type?: string;
  }
): Promise<DeviceRecord> {
  return apiJson<DeviceRecord>(`/api/v1/devices/${encodeURIComponent(deviceId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function pushDeviceConfig(
  deviceId: string,
  payload?: { template_id?: string | null; note?: string }
): Promise<DeviceRecord> {
  return apiJson<DeviceRecord>(`/api/v1/devices/${encodeURIComponent(deviceId)}/push-config`, {
    method: "POST",
    body: JSON.stringify(payload ?? {}),
  });
}

export function deleteDevice(deviceId: string): Promise<void> {
  return apiJson<void>(`/api/v1/devices/${encodeURIComponent(deviceId)}`, {
    method: "DELETE",
  });
}

export function listTemplates(siteId?: string): Promise<ConfigTemplate[]> {
  const qs = siteId ? `?site_id=${encodeURIComponent(siteId)}` : "";
  return apiJson<ConfigTemplate[]>(`/api/v1/templates${qs}`);
}

export function createTemplate(payload: {
  site_id: string;
  name: string;
  role: string;
  network_schema_json: Record<string, unknown>;
  wireless_schema_json: Record<string, unknown>;
  mesh_schema_json: Record<string, unknown>;
}): Promise<ConfigTemplate> {
  return apiJson<ConfigTemplate>("/api/v1/templates", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateTemplate(
  templateId: string,
  payload: Partial<{
    name: string;
    role: string;
    network_schema_json: Record<string, unknown>;
    wireless_schema_json: Record<string, unknown>;
    mesh_schema_json: Record<string, unknown>;
  }>
): Promise<ConfigTemplate> {
  return apiJson<ConfigTemplate>(`/api/v1/templates/${encodeURIComponent(templateId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteTemplate(templateId: string): Promise<void> {
  return apiJson<void>(`/api/v1/templates/${encodeURIComponent(templateId)}`, {
    method: "DELETE",
  });
}

export function getFleetTopology(siteId?: string): Promise<FleetTopology> {
  const qs = siteId ? `?site_id=${encodeURIComponent(siteId)}` : "";
  return apiJson<FleetTopology>(`/api/v1/fleet/topology${qs}`);
}

export function listFleetEvents(opts?: {
  siteId?: string;
  deviceId?: string;
  limit?: number;
}): Promise<AdoptionEventRecord[]> {
  const params = new URLSearchParams();
  if (opts?.siteId) params.set("site_id", opts.siteId);
  if (opts?.deviceId) params.set("device_id", opts.deviceId);
  if (opts?.limit) params.set("limit", String(opts.limit));
  const qs = params.toString() ? `?${params.toString()}` : "";
  return apiJson<AdoptionEventRecord[]>(`/api/v1/fleet/events${qs}`);
}

export function getEffectiveAddPackages(draft: BuilderDraftState): string[] {
  return [...draft.addPackages];
}

export function isBatmanAdvEnabled(draft: BuilderDraftState): boolean {
  return Boolean(
    (draft.role === "mesh_node" || draft.role === "mesh_router") && draft.useBatmanAdv
  );
}

export function createBuild(
  draft: BuilderDraftState,
  mode: BuildMode,
  selectedImageTypes: string[] = ["sysupgrade", "squashfs"]
): Promise<FirmwareBuild> {
  const hasActiveCustomOverride = Boolean(
    draft.useCustomUciOverride && draft.customUciDefaults?.trim()
  );
  return apiJson<FirmwareBuild>("/api/v1/builds", {
    method: "POST",
    body: JSON.stringify({
      openwrt_version: draft.openwrtVersion,
      target: draft.target,
      profile: draft.profile,
      role: draft.role,
      builder_mode: mode,
      engine: draft.engine,
      profile_default_packages: draft.profileDefaultPackages,
      defaults_completeness: draft.defaultsCompleteness,
      use_batman_adv: isBatmanAdvEnabled(draft),
      add_packages: getEffectiveAddPackages(draft),
      remove_packages: draft.removePackages,
      device_flash_mb: draft.deviceFlashMb,
      uci_config: hasActiveCustomOverride ? null : buildUciPayload(draft),
      custom_uci_defaults: hasActiveCustomOverride ? draft.customUciDefaults : null,
      selected_image_types: selectedImageTypes,
      run_qemu_preflight: draft.runQemuPreflight,
    }),
  });
}

export function listBuilds(): Promise<FirmwareBuild[]> {
  return apiJson<FirmwareBuild[]>("/api/v1/builds");
}

export function getBuild(buildId: string): Promise<FirmwareBuild> {
  return apiJson<FirmwareBuild>(`/api/v1/builds/${encodeURIComponent(buildId)}`);
}

export function deleteBuild(buildId: string): Promise<void> {
  return apiJson<void>(`/api/v1/builds/${encodeURIComponent(buildId)}`, {
    method: "DELETE",
  });
}

export function buildArtifactUrl(buildId: string, filename: string): string {
  return appendApiKey(`/api/v1/builds/${encodeURIComponent(buildId)}/artifacts/${encodeURIComponent(filename)}`);
}

export function buildWsUrl(buildId: string): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return appendApiKey(`${proto}//${window.location.host}/api/v1/ws/builds/${encodeURIComponent(buildId)}`);
}

export function startQemuVerify(
  buildId: string,
  opts?: { qemu_arch?: "x86_64" | "aarch64"; run_adoption_check?: boolean; timeout_sec?: number }
): Promise<QemuRun> {
  const payload: Record<string, unknown> = {
    qemu_arch: opts?.qemu_arch ?? "x86_64",
    timeout_sec: opts?.timeout_sec ?? 180,
  };
  if (opts?.run_adoption_check !== undefined) {
    payload.run_adoption_check = opts.run_adoption_check;
  }
  return apiJson<QemuRun>(`/api/v1/builds/${encodeURIComponent(buildId)}/qemu-verify`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function listQemuRuns(buildId?: string): Promise<QemuRun[]> {
  const qs = buildId ? `?build_id=${encodeURIComponent(buildId)}` : "";
  return apiJson<QemuRun[]>(`/api/v1/qemu/runs${qs}`);
}

export function getQemuRun(runId: string): Promise<QemuRun> {
  return apiJson<QemuRun>(`/api/v1/qemu/runs/${encodeURIComponent(runId)}`);
}

export function getQemuConsole(
  runId: string
): Promise<{ run_id: string; status: string; console: string }> {
  return apiJson(`/api/v1/qemu/runs/${encodeURIComponent(runId)}/console`);
}

export function stopQemuRun(runId: string): Promise<QemuRun> {
  return apiJson<QemuRun>(`/api/v1/qemu/runs/${encodeURIComponent(runId)}/stop`, {
    method: "POST",
  });
}

export function qemuWsUrl(runId: string): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return appendApiKey(`${proto}//${window.location.host}/api/v1/ws/qemu/${encodeURIComponent(runId)}`);
}

export function startQemuPreview(
  buildId: string,
  qemuArch: "x86_64" | "aarch64" = "x86_64"
): Promise<QemuPreviewStatus> {
  return apiJson<QemuPreviewStatus>(
    `/api/v1/builds/${encodeURIComponent(buildId)}/qemu-preview/start?qemu_arch=${encodeURIComponent(qemuArch)}`,
    { method: "POST" }
  );
}

export function getQemuPreviewStatus(): Promise<QemuPreviewStatus> {
  return apiJson<QemuPreviewStatus>("/api/v1/qemu/preview/status");
}

export function stopQemuPreview(): Promise<QemuPreviewStatus> {
  return apiJson<QemuPreviewStatus>("/api/v1/qemu/preview/stop", { method: "POST" });
}

export function getAppSettings(): Promise<AppSettings> {
  return apiJson<AppSettings>("/api/v1/settings");
}

export function updateAppSettings(payload: AppSettingsUpdate): Promise<AppSettings> {
  return apiJson<AppSettings>("/api/v1/settings", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function resetAppSettings(): Promise<AppSettings> {
  return apiJson<AppSettings>("/api/v1/settings/reset", { method: "POST" });
}

export function testAppSources(payload?: AppSettingsUpdate): Promise<SourceProbeResponse> {
  return apiJson<SourceProbeResponse>("/api/v1/settings/test-sources", {
    method: "POST",
    body: payload ? JSON.stringify(payload) : undefined,
  });
}

export function snapshotLocalTohDb(): Promise<AppSettings> {
  return apiJson<AppSettings>("/api/v1/settings/local-db/snapshot", { method: "POST" });
}

export function importLocalTohDb(payload?: unknown): Promise<AppSettings> {
  return apiJson<AppSettings>("/api/v1/settings/local-db/import", {
    method: "POST",
    body: JSON.stringify(payload !== undefined ? { payload } : {}),
  });
}

export function listHilPresets(): Promise<HilSocPreset[]> {
  return apiJson<HilSocPreset[]>("/api/v1/hil/presets");
}

export function getHilBridgeStatus(): Promise<HilBridgeStatus> {
  return apiJson<HilBridgeStatus>("/api/v1/hil/bridge/status");
}

export function listHilBenches(): Promise<HilBench[]> {
  return apiJson<HilBench[]>("/api/v1/hil/benches");
}

export function createHilBench(payload: HilBenchCreate): Promise<HilBench> {
  return apiJson<HilBench>("/api/v1/hil/benches", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function deleteHilBench(benchId: string): Promise<void> {
  return apiJson<void>(`/api/v1/hil/benches/${encodeURIComponent(benchId)}`, {
    method: "DELETE",
  });
}

export function startHilVerify(
  buildId: string,
  payload: {
    bench_id: string;
    boot_mode?: "initramfs_ram_only";
    run_wifi_checks?: boolean;
    run_adoption_check?: boolean;
  }
): Promise<HilRun> {
  return apiJson<HilRun>(`/api/v1/builds/${encodeURIComponent(buildId)}/hil-verify`, {
    method: "POST",
    body: JSON.stringify({
      boot_mode: "initramfs_ram_only",
      run_wifi_checks: true,
      ...payload,
    }),
  });
}

export function listHilRuns(opts?: {
  build_id?: string;
  bench_id?: string;
  limit?: number;
}): Promise<HilRun[]> {
  const params = new URLSearchParams();
  if (opts?.build_id) params.set("build_id", opts.build_id);
  if (opts?.bench_id) params.set("bench_id", opts.bench_id);
  if (opts?.limit) params.set("limit", String(opts.limit));
  const qs = params.toString() ? `?${params.toString()}` : "";
  return apiJson<HilRun[]>(`/api/v1/hil/runs${qs}`);
}

export function getHilRun(runId: string): Promise<HilRun> {
  return apiJson<HilRun>(`/api/v1/hil/runs/${encodeURIComponent(runId)}`);
}

export function getHilUartLog(
  runId: string
): Promise<{ run_id: string; status: string; uart: string }> {
  return apiJson(`/api/v1/hil/runs/${encodeURIComponent(runId)}/uart`);
}

export function stopHilRun(runId: string): Promise<HilRun> {
  return apiJson<HilRun>(`/api/v1/hil/runs/${encodeURIComponent(runId)}/stop`, {
    method: "POST",
  });
}

export function sendHilUartCommand(
  benchId: string,
  command: string,
  timeoutSec = 15
): Promise<HilUartCommandResponse> {
  return apiJson<HilUartCommandResponse>(
    `/api/v1/hil/benches/${encodeURIComponent(benchId)}/uart-command`,
    {
      method: "POST",
      body: JSON.stringify({ command, timeout_sec: timeoutSec }),
    }
  );
}

export function hilWsUrl(runId: string): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return appendApiKey(`${proto}//${window.location.host}/api/v1/ws/hil/${encodeURIComponent(runId)}`);
}
