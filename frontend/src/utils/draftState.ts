import type { BuilderDraftState, DeviceRole, RolePreset } from "../types/forge";

export function sanitizeDraftForStorage(draft: BuilderDraftState): BuilderDraftState {
  return {
    ...draft,
    wifiKey: "",
    meshKey: "",
    adminPassword: "",
    rootPassword: "",
    sshAuthorizedKey: "",
    enrollmentToken: "",
    customUciDefaults: null,
    useCustomUciOverride: false,
    customUciSnapshotKey: null,
  };
}

export function computeSettingsFingerprint(draft: BuilderDraftState): string {
  return JSON.stringify({
    role: draft.role,
    disabledServicesOverride: draft.disabledServicesOverride,
    hostname: draft.hostname,
    timezone: draft.timezone,
    countryCode: draft.countryCode,
    lanProto: draft.lanProto,
    lanIp: draft.lanIp,
    lanNetmask: draft.lanNetmask,
    gateway: draft.gateway,
    lanDns: draft.lanDns,
    wanProto: draft.wanProto,
    vlans: draft.vlans,
    ssid: draft.ssid,
    wifiEncryption: draft.wifiEncryption,
    hasWifiKey: Boolean(draft.wifiKey),
    wifiKeyLen: draft.wifiKey.length,
    guestIsolate: draft.guestIsolate,
    fastRoaming: draft.fastRoaming,
    meshId: draft.meshId,
    hasMeshKey: Boolean(draft.meshKey),
    meshKeyLen: draft.meshKey.length,
    useBatmanAdv: draft.useBatmanAdv,
    adminUsername: draft.adminUsername,
    hasAdminPassword: Boolean(draft.adminPassword),
    adminPasswordLen: draft.adminPassword.length,
    hasRootPassword: Boolean(draft.rootPassword),
    rootPasswordLen: draft.rootPassword.length,
    hasSshKey: Boolean(draft.sshAuthorizedKey.trim()),
    sshKeyLen: draft.sshAuthorizedKey.trim().length,
    adoptionEnabled: draft.adoptionEnabled,
    siteId: draft.siteId,
    controllerUrl: draft.controllerUrl,
    hasEnrollmentToken: Boolean(draft.enrollmentToken),
    enrollmentTokenLen: draft.enrollmentToken.length,
    autoAdopt: draft.autoAdopt,
  });
}

export function getEffectiveDisabledServices(
  role: DeviceRole | null,
  roles: RolePreset[],
  override: string[] | null,
): string[] {
  if (override !== null) {
    return override;
  }
  if (!role) return [];
  return roles.find((r) => r.id === role)?.disabled_services ?? [];
}

export function applyRoleSelection(
  prev: BuilderDraftState,
  newRole: DeviceRole | null,
  roles: RolePreset[],
): BuilderDraftState {
  const preset = newRole ? roles.find((r) => r.id === newRole) : undefined;
  const isDefaultHostname =
    !prev.hostname.trim() ||
    prev.hostname === "openwrt-forge-node" ||
    /^forge-[a-z-]+-01$/.test(prev.hostname);

  const nextHostname =
    isDefaultHostname && newRole
      ? `forge-${newRole.replace("_", "-")}-01`
      : prev.hostname;

  const nextLanProto = preset
    ? preset.routing_enabled
      ? "static"
      : "dhcp"
    : prev.lanProto;

  return {
    ...prev,
    role: newRole,
    disabledServicesOverride: null,
    hostname: nextHostname,
    lanProto: nextLanProto,
  };
}
