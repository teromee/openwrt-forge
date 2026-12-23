export type DeviceRole =
  | "router"
  | "dumb_ap"
  | "smart_ap"
  | "mesh_node"
  | "mesh_router";

export type BuildMode = "simple" | "advanced";
export type BuildEngine = "asu" | "local_imagebuilder";
export type PackageManagerType = "apk" | "opkg";

export interface RolePreset {
  id: DeviceRole;
  display_name: string;
  summary: string;
  routing_enabled: boolean;
  dhcp_dns_enabled: boolean;
  firewall_enabled: boolean;
  vlan_aware: boolean;
  mesh_enabled: boolean;
  add_packages: string[];
  optional_packages: string[];
  remove_packages: string[];
  disabled_services: string[];
}

export interface ProfileCandidate {
  id: string;
  label: string;
  layout: string;
}

export type ProfileStatus =
  | "verified"
  | "ambiguous"
  | "unverified"
  | "unsupported_in_release"
  | "offline_unverified";

export type DefaultsCompleteness = "unknown" | "partial" | "complete";

export interface ProfileLookupResponse {
  status: "verified" | "ambiguous" | "unsupported_in_release" | "offline_unverified";
  profile: string;
  target: string;
  arch_packages: string;
  default_packages: string[];
  candidates: ProfileCandidate[];
  detail: string;
}

export interface TohDevice {
  brand: string;
  model: string;
  version: string;
  target: string;
  subtarget: string;
  package_architecture: string;
  flash_mb: number | null;
  ram_mb: number | null;
  wlan_hardware: string;
  fcc_id: string;
  supported_current_rel: string;
  device_page: string;
  comments: string;
  installation_method: string;
  recovery_method: string;
  asu_profile: string;
  install_layout: string;
  reviewed_release: string;
  profile_status: "verified" | "ambiguous" | "unverified";
  candidate_profiles: ProfileCandidate[];
  score: number;
  warnings: string[];
}

export interface TohSearchResponse {
  total_cached: number;
  matches: TohDevice[];
}

export interface TohStatusResponse {
  total_cached: number;
  source: string;
  last_synced_at: string | null;
  last_checked_at: string | null;
  last_added_count: number;
  last_updated_count: number;
  cache_fresh: boolean;
}

export interface TohSyncResult {
  status: "updated" | "up_to_date" | string;
  added: number;
  updated: number;
  total: number;
  last_synced_at: string | null;
  last_checked_at: string | null;
}

export interface DeviceRecord {
  id: string;
  mac_address: string;
  hostname: string;
  site_id: string;
  role: string;
  template_id?: string | null;
  hardware_target: string;
  hardware_profile: string;
  openwrt_version: string;
  firmware_build_id?: string | null;
  adoption_state: string;
  ip_address: string | null;
  uplink_device_id?: string | null;
  uplink_type: string;
  config_version_desired: number;
  config_version_applied: number;
  last_seen_at: string | null;
  telemetry_json: Record<string, unknown>;
}

export interface ConfigTemplate {
  id: string;
  site_id: string;
  name: string;
  role: string;
  network_schema_json: Record<string, unknown>;
  wireless_schema_json: Record<string, unknown>;
  mesh_schema_json: Record<string, unknown>;
  version: number;
  updated_at: string;
  assigned_device_count: number;
}

export interface AdoptionEventRecord {
  id: number;
  device_id: string | null;
  device_hostname: string | null;
  event_type: string;
  severity: "info" | "warning" | "error" | string;
  payload_json: Record<string, unknown>;
  created_at: string;
}

export interface TopologyNode {
  id: string;
  hostname: string;
  mac_address: string;
  site_id: string;
  site_name: string;
  role: string;
  adoption_state: string;
  ip_address: string | null;
  openwrt_version: string;
  hardware_profile: string;
  template_id: string | null;
  template_name: string | null;
  uplink_device_id: string | null;
  uplink_type: string;
  config_version_desired: number;
  config_version_applied: number;
  tier: "gateway" | "downstream";
  last_seen_at: string | null;
  telemetry_json: Record<string, unknown>;
}

export interface TopologyEdge {
  source: string;
  target: string;
  link_type: string;
  inferred: boolean;
}

export interface FleetTopology {
  sites: {
    id: string;
    name: string;
    controller_url: string;
    country_code: string;
    auto_adopt: boolean;
  }[];
  nodes: TopologyNode[];
  edges: TopologyEdge[];
  summary: {
    total_sites: number;
    total_devices: number;
    online: number;
    pending_adoption: number;
    degraded: number;
    offline: number;
  };
}

export interface WifiSecurityOption {
  value: string;
  label: string;
  legacy?: boolean;
  insecure?: boolean;
  requiresKey: boolean;
}

export const WIFI_SECURITY_OPTIONS: WifiSecurityOption[] = [
  { value: "sae-mixed", label: "WPA2/WPA3 Mixed (Recommended)", requiresKey: true },
  { value: "sae", label: "WPA3-SAE Only", requiresKey: true },
  { value: "psk2+ccmp", label: "WPA2-PSK (AES)", requiresKey: true },
  {
    value: "psk",
    label: "WPA-PSK — Legacy (for Legacy devices)",
    legacy: true,
    requiresKey: true,
  },
  {
    value: "wep+open",
    label: "WEP — Legacy (for Legacy devices, insecure)",
    legacy: true,
    insecure: true,
    requiresKey: true,
  },
  {
    value: "none",
    label: "Open (No Encryption)",
    insecure: true,
    requiresKey: false,
  },
];

export interface PackageConflictRemoval {
  removed_package: string;
  replaced_by: string;
  reason: string;
}

export interface HardConflict {
  package_a: string;
  package_b: string;
  reason: string;
  options: string[];
}

export interface FlashEstimate {
  estimated_added_kb: number;
  estimated_removed_kb: number;
  net_delta_kb: number;
  device_flash_mb: number | null;
  warnings: string[];
}

export interface PackageResolveRequest {
  openwrt_version: string;
  target: string;
  profile: string;
  role: DeviceRole | null;
  profile_default_packages: string[];
  defaults_completeness?: DefaultsCompleteness;
  use_batman_adv?: boolean;
  add_packages: string[];
  remove_packages: string[];
  device_flash_mb: number | null;
  diff_packages: boolean;
}

export interface PackageResolveResponse {
  openwrt_version: string;
  package_manager: PackageManagerType;
  role: DeviceRole | null;
  defaults_completeness: DefaultsCompleteness;
  resolution_source?: "versioned_index" | "builtin_rules_estimate";
  resolution_note?: string;
  keeping: string[];
  adding: string[];
  auto_dependencies: string[];
  removing_due_to_conflict: PackageConflictRemoval[];
  explicitly_removed: string[];
  hard_conflicts: HardConflict[];
  disabled_services: string[];
  final_asu_packages: string[];
  flash_estimate: FlashEstimate;
  can_build: boolean;
}

export interface Site {
  id: string;
  name: string;
  timezone: string;
  country_code: string;
  controller_url: string;
  auto_adopt: boolean;
  created_at: string;
}

export interface ReleaseBranch {
  branch: string;
  label: string;
  package_manager: PackageManagerType;
  latest: string;
  versions: string[];
}

export interface ReleasesResponse {
  source: string;
  branches: ReleaseBranch[];
}

export interface SiteCreateResponse extends Site {
  enrollment_token: string;
}

export interface VlanEntry {
  vlan_id: number;
  name: string;
  ports: string[];
}

export interface WirelessSsidConfig {
  radio: string;
  ssid: string;
  encryption: string;
  key: string;
  network: string;
  isolate: boolean;
  fast_roaming: boolean;
}

export interface MeshConfig {
  radio: string;
  mesh_id: string;
  mesh_key: string;
  use_batman_adv: boolean;
}

export interface UciGenerateResponse {
  script: string;
  size_bytes: number;
  max_asu_bytes: number;
  fits_asu_limit: boolean;
  warnings: string[];
}

export interface BuildArtifact {
  filename: string;
  original_filename?: string;
  image_type: string;
  size_bytes: number;
  sha256: string;
}

export interface QemuCheckItem {
  label: string;
  passed: boolean;
  skipped?: boolean;
  detail: string;
}

export interface QemuRun {
  id: string;
  build_id: string;
  qemu_arch: "x86_64" | "aarch64" | string;
  qemu_target: string;
  shadow_packages_json: string[];
  filtered_hw_packages_json: string[];
  status:
    | "queued"
    | "building_test_image"
    | "booting"
    | "running_checks"
    | "passed"
    | "failed"
    | "timed_out"
    | "stopped"
    | string;
  boot_duration_sec: number | null;
  checks_json: Record<string, QemuCheckItem | unknown>;
  console_log_path: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface QemuPreviewStatus {
  running: boolean;
  status: "stopped" | "preparing" | "building_test_image" | "booting" | "ready" | "error" | "offline" | string;
  stage?: string;
  progress_pct?: number;
  build_id: string | null;
  qemu_arch: string;
  webui_url: string;
  boot_duration_sec: number | null;
  error: string | null;
  log_tail: string;
}

export interface FirmwareBuild {
  id: string;
  target: string;
  profile: string;
  openwrt_version: string;
  role: string;
  builder_mode: string;
  engine: string;
  requested_packages_json: string[];
  resolved_packages_json: string[];
  conflict_report_json: Record<string, unknown>;
  has_uci_defaults?: boolean;
  uci_defaults_size_bytes?: number | null;
  asu_request_hash: string | null;
  status: "queued" | "building" | "succeeded" | "failed" | string;
  artifacts_json: BuildArtifact[];
  qemu_run_id: string | null;
  created_at: string;
}

export interface HealthStatus {
  status: string;
  database: string;
  toh_cached_devices: number;
  supported_package_managers: string[];
  source_priority?: SourcePriority;
}

export type SourcePriority = "remote_first" | "local_first" | "local_only";

export interface LocalMirrorStatus {
  local_mirror_dir: string;
  local_mirror_exists: boolean;
  has_local_overview: boolean;
  local_profile_files: number;
  local_package_index_files: number;
  local_toh_db_path: string;
  local_toh_db_exists: boolean;
  local_toh_db_size_bytes: number | null;
  local_toh_db_device_count: number | null;
  local_toh_db_updated_at: string | null;
  cached_toh_devices: number;
  cached_toh_source: string;
  cached_asu_profiles: number;
  cached_package_indices: number;
}

export interface AppSettings {
  source_priority: SourcePriority;
  asu_urls: string[];
  package_download_urls: string[];
  toh_urls: string[];
  local_mirror_dir: string;
  local_toh_db_path: string;
  cache_ttl_seconds: number;
  http_timeout_seconds: number;
  using_defaults: boolean;
  status: LocalMirrorStatus;
}

export interface AppSettingsUpdate {
  source_priority?: SourcePriority;
  asu_urls?: string[];
  package_download_urls?: string[];
  toh_urls?: string[];
  local_mirror_dir?: string;
  local_toh_db_path?: string;
  cache_ttl_seconds?: number;
  http_timeout_seconds?: number;
}

export interface SourceProbeItem {
  category: "asu" | "packages" | "toh" | "local_mirror" | "local_toh_db" | string;
  target: string;
  ok: boolean;
  skipped_by_mode: boolean;
  status_code: number | null;
  latency_ms: number | null;
  detail: string;
}

export interface SourceProbeResponse {
  source_priority: SourcePriority;
  results: SourceProbeItem[];
}

export type HilPowerControlType = "manual" | "usb_relay" | "tasmota_http" | "shelly_http";

export interface HilBench {
  id: string;
  name: string;
  hardware_target: string;
  hardware_profile: string;
  board_model: string;
  serial_port: string;
  baud_rate: number;
  tftp_bind_ip: string;
  uboot_load_addr: string;
  power_control_type: HilPowerControlType | string;
  power_control_config_json: Record<string, unknown>;
  status: "idle" | "busy" | "offline" | string;
  detected_flash_chip: string | null;
  last_seen_at: string | null;
}

export interface HilBenchCreate {
  name: string;
  hardware_target: string;
  hardware_profile: string;
  board_model: string;
  serial_port: string;
  baud_rate: number;
  tftp_bind_ip: string;
  uboot_load_addr: string;
  power_control_type: HilPowerControlType;
  power_control_config_json?: Record<string, unknown>;
}

export interface HilRun {
  id: string;
  build_id: string;
  bench_id: string;
  boot_mode: "initramfs_ram_only" | "sysupgrade_flash" | string;
  shadow_profile_used: string;
  status:
    | "queued"
    | "building_initramfs"
    | "awaiting_power_cycle"
    | "tftp_loading"
    | "booting"
    | "running_checks"
    | "passed"
    | "failed"
    | "timed_out"
    | "stopped"
    | string;
  boot_duration_sec: number | null;
  checks_json: Record<string, QemuCheckItem | unknown>;
  uart_log_path: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface HilSerialPort {
  device: string;
  description: string;
  hwid: string;
  vid_pid: string;
  chipset?: string;
  by_id_path?: string;
  recommended?: boolean;
}

export interface HilBridgeStatus {
  online: boolean;
  bridge_url: string;
  active_runs: string[];
  serial_ports: HilSerialPort[];
  error: string | null;
}

export interface HilUartCommandResponse {
  ok: boolean;
  bench_id: string;
  serial_port: string;
  command: string;
  output: string;
  blocked: boolean;
  reason: string | null;
}

export type HilBootloaderType = "uboot" | "cfe" | "redboot" | "custom";

export interface HilSocPreset {
  id: string;
  label: string;
  soc_family: string;
  hardware_target: string;
  hardware_profile: string;
  board_model: string;
  bootloader_type: HilBootloaderType;
  baud_rate: number;
  uboot_load_addr: string;
  boot_command: string;
  uboot_interrupt_key: string;
  uboot_prompt_regex: string;
  default_wifi_check: boolean;
  notes: string;
}

/** Shared bidirectional draft state synced between Simple 5-Step Wizard and Advanced Mode. */
export interface BuilderDraftState {
  role: DeviceRole | null;
  openwrtBranch: string;
  openwrtVersion: string;
  engine: BuildEngine;
  target: string;
  profile: string;
  profileStatus: ProfileStatus;
  candidateProfiles: ProfileCandidate[];
  deviceLabel: string;
  deviceFlashMb: number | null;
  hardwareWarnings: string[];
  profileDefaultPackages: string[];
  defaultsCompleteness: DefaultsCompleteness;
  addPackages: string[];
  removePackages: string[];
  disabledServicesOverride: string[] | null;
  hostname: string;
  timezone: string;
  countryCode: string;
  lanProto: "static" | "dhcp";
  lanIp: string;
  lanNetmask: string;
  gateway: string;
  lanDns: string;
  wanProto: "dhcp" | "pppoe" | "static";
  vlans: VlanEntry[];
  ssid: string;
  wifiEncryption: string;
  wifiKey: string;
  guestIsolate: boolean;
  fastRoaming: boolean;
  meshId: string;
  meshKey: string;
  useBatmanAdv: boolean;
  adminUsername: string;
  adminPassword: string;
  rootPassword: string;
  sshAuthorizedKey: string;
  adoptionEnabled: boolean;
  siteId: string;
  controllerUrl: string;
  enrollmentToken: string;
  autoAdopt: boolean;
  runQemuPreflight: boolean;
  customUciDefaults: string | null;
  useCustomUciOverride: boolean;
  customUciSnapshotKey: string | null;
}

export const DEFAULT_BASE_PACKAGES = [
  "base-files",
  "busybox",
  "dnsmasq",
  "dropbear",
  "firewall4",
  "nftables",
  "odhcpd-ipv6only",
  "procd",
  "uclient-fetch",
  "wpad-basic-mbedtls",
];

export const INITIAL_DRAFT: BuilderDraftState = {
  role: "router",
  openwrtBranch: "25.12",
  openwrtVersion: "25.12.6",
  engine: "asu",
  target: "mediatek/filogic",
  profile: "cudy_wr3000s-v1",
  profileStatus: "verified",
  candidateProfiles: [],
  deviceLabel: "Cudy WR3000S v1",
  deviceFlashMb: 128,
  hardwareWarnings: [
    "Hardware revision notice: late-2025 Cudy 3000-series units with F50L1G41LC SPI-NAND flash require OpenWrt >= 24.10.5.",
  ],
  profileDefaultPackages: [],
  defaultsCompleteness: "unknown",
  addPackages: [],
  removePackages: [],
  disabledServicesOverride: null,
  hostname: "forge-router-01",
  timezone: "UTC",
  countryCode: "US",
  lanProto: "static",
  lanIp: "192.168.1.1",
  lanNetmask: "255.255.255.0",
  gateway: "",
  lanDns: "",
  wanProto: "dhcp",
  vlans: [
    { vlan_id: 10, name: "corp", ports: ["lan1:t", "lan2:u*"] },
    { vlan_id: 20, name: "guest", ports: ["lan1:t"] },
  ],
  ssid: "OpenWrt-Forge",
  wifiEncryption: "sae-mixed",
  wifiKey: "",
  guestIsolate: false,
  fastRoaming: true,
  meshId: "forge-mesh-01",
  meshKey: "",
  useBatmanAdv: false,
  adminUsername: "root",
  adminPassword: "",
  rootPassword: "",
  sshAuthorizedKey: "",
  adoptionEnabled: false,
  siteId: "",
  controllerUrl: "http://192.168.1.10:8000",
  enrollmentToken: "",
  autoAdopt: false,
  runQemuPreflight: false,
  customUciDefaults: null,
  useCustomUciOverride: false,
  customUciSnapshotKey: null,
};
