import {
  AlertTriangle,
  Network,
  Package,
  Plus,
  RefreshCw,
  Rocket,
  Server,
  Terminal,
  Trash2,
  Wifi,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  createBuild,
  generateUci,
  getAsuReleases,
  getEffectiveAddPackages,
  getSiteEnrollmentToken,
  isBatmanAdvEnabled,
  resolveAsuProfile,
  resolvePackages,
} from "../api/client";
import {
  WIFI_SECURITY_OPTIONS,
  type BuildEngine,
  type BuilderDraftState,
  type DeviceRole,
  type FirmwareBuild,
  type PackageResolveResponse,
  type ProfileLookupResponse,
  type ReleaseBranch,
  type RolePreset,
  type Site,
} from "../types/forge";
import {
  applyRoleSelection,
  computeSettingsFingerprint,
  getEffectiveDisabledServices,
} from "../utils/draftState";
import { BuildOptionsModal } from "./BuildOptionsModal";
import { BuildProgressCard } from "./BuildProgressCard";
import { ConflictDiffPanel } from "./ConflictDiffPanel";
import { SecretInput } from "./SecretInput";

interface Props {
  draft: BuilderDraftState;
  setDraft: React.Dispatch<React.SetStateAction<BuilderDraftState>>;
  roles: RolePreset[];
  sites: Site[];
  onBuildCreated: (build: FirmwareBuild) => void;
  onBuildUpdated: (build: FirmwareBuild) => void;
}

type AdvSection = "target" | "network" | "wireless" | "adoption" | "packages" | "uci";

const CATALOG_GROUPS: Record<string, string[]> = {
  "Wireless & Mesh": [
    "wpad-mbedtls",
    "wpad-mesh-mbedtls",
    "wpad-openssl",
    "usteer",
    "kmod-batman-adv",
    "batctl-full",
    "hostapd-utils",
  ],
  "Networking & DNS": [
    "dnsmasq-full",
    "dnsmasq",
    "firewall4",
    "firewall",
    "ip-full",
    "iw-full",
    "sqm-scripts",
    "luci-app-sqm",
  ],
  "VPN & Diagnostics": [
    "kmod-wireguard",
    "wireguard-tools",
    "luci-proto-wireguard",
    "tcpdump",
    "htop",
    "curl",
    "ca-bundle",
  ],
  "LuCI & Web": ["luci", "luci-ssl", "luci-ssl-openssl"],
};

const COMMON_SERVICES = ["dnsmasq", "odhcpd", "firewall", "uhttpd", "dropbear"];

export function AdvancedBuilder({
  draft,
  setDraft,
  roles,
  sites,
  onBuildCreated,
  onBuildUpdated,
}: Props) {
  const [section, setSection] = useState<AdvSection>("target");
  const [customPkg, setCustomPkg] = useState("");
  const [resolution, setResolution] = useState<PackageResolveResponse | null>(null);
  const [resolving, setResolving] = useState(false);
  const [building, setBuilding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [uciLoading, setUciLoading] = useState(false);
  const [generatedUciPreview, setGeneratedUciPreview] = useState<string | null>(null);
  const [generatedUciBytes, setGeneratedUciBytes] = useState<number | null>(null);
  const [generatedUciFits, setGeneratedUciFits] = useState<boolean | null>(null);
  const [activeBuild, setActiveBuild] = useState<FirmwareBuild | null>(null);
  const [showBuildModal, setShowBuildModal] = useState(false);
  const [releaseBranches, setReleaseBranches] = useState<ReleaseBranch[]>([]);
  const [profileLookup, setProfileLookup] = useState<ProfileLookupResponse | null>(null);
  const [siteTokenLoading, setSiteTokenLoading] = useState(false);
  const [siteTokenNotice, setSiteTokenNotice] = useState<string | null>(null);
  const [siteTokenError, setSiteTokenError] = useState<string | null>(null);
  const siteTokenReqRef = useRef(0);

  function loadSiteToken(siteId: string) {
    const reqId = ++siteTokenReqRef.current;
    if (!siteId) {
      setSiteTokenLoading(false);
      setSiteTokenNotice(null);
      setSiteTokenError(null);
      return;
    }
    setSiteTokenLoading(true);
    setSiteTokenNotice(null);
    setSiteTokenError(null);
    getSiteEnrollmentToken(siteId)
      .then((res) => {
        if (siteTokenReqRef.current !== reqId) return;
        setDraft((prev) =>
          prev.siteId === siteId ? { ...prev, enrollmentToken: res.enrollment_token } : prev
        );
        setSiteTokenNotice(`Auto-loaded shared enrollment token for "${res.name}".`);
      })
      .catch((err) => {
        if (siteTokenReqRef.current !== reqId) return;
        setSiteTokenError(
          err instanceof Error
            ? err.message
            : "Could not load site enrollment token. Rotate token under Sites & Adoption or paste it manually."
        );
      })
      .finally(() => {
        if (siteTokenReqRef.current === reqId) {
          setSiteTokenLoading(false);
        }
      });
  }

  useEffect(() => {
    getAsuReleases(false)
      .then((res) => setReleaseBranches(res.branches))
      .catch(() => {});
  }, []);

  useEffect(() => {
    const targetParts = draft.target.trim().split("/").filter(Boolean);
    if (targetParts.length !== 2 || !draft.profile.trim() || !draft.openwrtVersion.trim()) {
      return;
    }
    let active = true;
    const timer = window.setTimeout(() => {
      resolveAsuProfile({
        version: draft.openwrtVersion,
        target: draft.target.trim(),
        profile: draft.profile.trim(),
      })
        .then((res) => {
          if (!active) return;
          setProfileLookup(res);
          setDraft((prev) => {
            if (res.status === "verified") {
              const nextDefaults = res.default_packages;
              const nextComp = nextDefaults.length > 0 ? "complete" : prev.defaultsCompleteness;
              if (
                prev.profileStatus === "verified" &&
                prev.defaultsCompleteness === nextComp &&
                prev.profileDefaultPackages.length === nextDefaults.length
              ) {
                return prev;
              }
              return {
                ...prev,
                profileStatus: "verified",
                candidateProfiles: [],
                profileDefaultPackages: nextDefaults,
                defaultsCompleteness: nextComp,
              };
            }
            if (res.status === "unsupported_in_release") {
              return {
                ...prev,
                profileStatus: "unsupported_in_release",
                candidateProfiles: res.candidates,
                profileDefaultPackages: [],
                defaultsCompleteness: "unknown",
              };
            }
            if (res.status === "offline_unverified") {
              return { ...prev, profileStatus: "offline_unverified" };
            }
            return prev;
          });
        })
        .catch(() => {});
    }, 250);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [draft.openwrtVersion, draft.target, draft.profile, setDraft]);

  useEffect(() => {
    let active = true;
    setResolving(true);
    resolvePackages({
      openwrt_version: draft.openwrtVersion,
      target: draft.target,
      profile: draft.profile,
      role: draft.role,
      profile_default_packages: draft.profileDefaultPackages,
      defaults_completeness: draft.defaultsCompleteness,
      use_batman_adv: isBatmanAdvEnabled(draft),
      add_packages: getEffectiveAddPackages(draft),
      remove_packages: draft.removePackages,
      device_flash_mb: draft.deviceFlashMb,
      diff_packages: true,
    })
      .then((res) => {
        if (active) setResolution(res);
      })
      .catch((err) => {
        if (active) {
          setResolution(null);
          setError(err instanceof Error ? err.message : "Package resolution failed");
        }
      })
      .finally(() => {
        if (active) setResolving(false);
      });

    return () => {
      active = false;
    };
  }, [
    draft.openwrtVersion,
    draft.target,
    draft.profile,
    draft.role,
    draft.profileDefaultPackages,
    draft.defaultsCompleteness,
    draft.addPackages,
    draft.removePackages,
    draft.deviceFlashMb,
    draft.useBatmanAdv,
  ]);

  function addPackage(pkg: string) {
    const cleaned = pkg.trim();
    if (!cleaned) return;
    if (cleaned.startsWith("-")) {
      const rem = cleaned.slice(1).trim();
      if (!rem) return;
      setDraft((prev) => ({
        ...prev,
        addPackages: prev.addPackages.filter((p) => p !== rem),
        removePackages: prev.removePackages.includes(rem)
          ? prev.removePackages
          : [...prev.removePackages, rem],
      }));
      return;
    }
    setDraft((prev) => ({
      ...prev,
      removePackages: prev.removePackages.filter((p) => p !== cleaned),
      addPackages: prev.addPackages.includes(cleaned)
        ? prev.addPackages
        : [...prev.addPackages, cleaned],
    }));
  }

  function removeFromAdds(pkg: string) {
    setDraft((prev) => ({
      ...prev,
      addPackages: prev.addPackages.filter((p) => p !== pkg),
    }));
  }

  function removeFromRemoves(pkg: string) {
    setDraft((prev) => ({
      ...prev,
      removePackages: prev.removePackages.filter((p) => p !== pkg),
    }));
  }

  function toggleDisabledService(svc: string) {
    setDraft((prev) => {
      const current = getEffectiveDisabledServices(prev.role, roles, prev.disabledServicesOverride);
      const next = current.includes(svc)
        ? current.filter((s) => s !== svc)
        : [...current, svc];
      return {
        ...prev,
        disabledServicesOverride: next,
      };
    });
  }

  function handleResolveHardConflict(keepPkg: string, removePkg: string) {
    if (keepPkg === "Disable BATMAN-adv") {
      setDraft((prev) => ({ ...prev, useBatmanAdv: false }));
      return;
    }
    if (keepPkg.startsWith("Retain ")) {
      const pkg = keepPkg.slice(7).trim();
      setDraft((prev) => ({
        ...prev,
        removePackages: prev.removePackages.filter((p) => p !== pkg),
      }));
      return;
    }
    if (keepPkg.startsWith("Keep ")) {
      const pkg = keepPkg.slice(5).trim();
      setDraft((prev) => ({
        ...prev,
        removePackages: prev.removePackages.filter((p) => p !== pkg),
      }));
      return;
    }
    if (keepPkg.startsWith("Remove ")) {
      const pkg = keepPkg.slice(7).trim();
      addPackage(`-${pkg}`);
      return;
    }
    setDraft((prev) => ({
      ...prev,
      addPackages: prev.addPackages.filter((p) => p !== removePkg),
      removePackages: prev.removePackages.includes(removePkg)
        ? prev.removePackages
        : [...prev.removePackages, removePkg],
    }));
    addPackage(keepPkg);
  }

  async function handleRefreshUci() {
    setUciLoading(true);
    setError(null);
    try {
      const res = await generateUci(draft);
      setGeneratedUciPreview(res.script);
      setGeneratedUciBytes(res.size_bytes);
      setGeneratedUciFits(res.fits_asu_limit);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate UCI defaults script");
    } finally {
      setUciLoading(false);
    }
  }

  function handleEditAsCustomOverride() {
    const seed = generatedUciPreview ?? draft.customUciDefaults ?? "";
    const fp = computeSettingsFingerprint(draft);
    setDraft((prev) => ({
      ...prev,
      useCustomUciOverride: true,
      customUciDefaults: seed,
      customUciSnapshotKey: fp,
    }));
  }

  function handleRevertToAutoGenerated() {
    setDraft((prev) => ({
      ...prev,
      useCustomUciOverride: false,
      customUciDefaults: null,
      customUciSnapshotKey: null,
    }));
  }

  async function handleConfirmBuild(selectedImageTypes: string[]) {
    setShowBuildModal(false);
    if (draft.engine === "local_imagebuilder") {
      setError(
        "Local Docker ImageBuilder is not yet implemented (Phase 5); remote ASU fallback is disabled. Switch Build Engine to OpenWrt ASU API v1."
      );
      return;
    }
    setBuilding(true);
    setError(null);
    try {
      const created = await createBuild(draft, "advanced", selectedImageTypes);
      setActiveBuild(created);
      onBuildCreated(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to submit build");
    } finally {
      setBuilding(false);
    }
  }

  const selectedSecurity = WIFI_SECURITY_OPTIONS.find(
    (o) => o.value === draft.wifiEncryption
  );

  const sectionTabs: { id: AdvSection; label: string; icon: typeof Package }[] = [
    { id: "target", label: "Target & Engine", icon: Rocket },
    { id: "network", label: "Network, IP & VLANs", icon: Network },
    { id: "wireless", label: "Wi-Fi, Mesh & Services", icon: Wifi },
    { id: "adoption", label: "Adoption & SSH", icon: Server },
    { id: "packages", label: "Packages", icon: Package },
    { id: "uci", label: "UCI Script", icon: Terminal },
  ];

  return (
    <div className="grid gap-6 xl:grid-cols-12">
      {/* Left Column: Full Categorized Advanced Controls */}
      <div className="space-y-4 xl:col-span-7">
        {/* Section Switcher */}
        <div className="flex flex-wrap gap-1.5 rounded-xl border border-slate-800 bg-slate-900/70 p-2">
          {sectionTabs.map((t) => {
            const Icon = t.icon;
            const active = section === t.id;
            return (
              <button
                key={t.id}
                type="button"
                onClick={() => setSection(t.id)}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                  active
                    ? "bg-indigo-600 text-white"
                    : "text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                {t.label}
              </button>
            );
          })}
        </div>

        {/* 1. Target / Version / Engine */}
        {section === "target" && (
          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <h2 className="text-sm font-semibold text-slate-100">
              Target, Release &amp; Build Engine
            </h2>
            <div className="mt-3 grid gap-3 md:grid-cols-2">
              <div className="space-y-2">
                <div>
                  <label className="mb-1 block text-xs text-slate-400">OpenWrt Release Branch</label>
                  <select
                    value={draft.openwrtBranch}
                    onChange={(e) => {
                      const chosen = releaseBranches.find((b) => b.branch === e.target.value);
                      setDraft((prev) => ({
                        ...prev,
                        openwrtBranch: e.target.value,
                        openwrtVersion: chosen?.latest ?? prev.openwrtVersion,
                      }));
                    }}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                  >
                    {(releaseBranches.length > 0
                      ? releaseBranches
                      : [
                          {
                            branch: "25.12",
                            label: "25.12 Stable (apk)",
                            package_manager: "apk" as const,
                            latest: "25.12.6",
                            versions: ["25.12.6", "25.12.5", "25.12.4", "25.12.3", "25.12.2", "25.12.1", "25.12.0"],
                          },
                          {
                            branch: "24.10",
                            label: "24.10 Old Stable (opkg)",
                            package_manager: "opkg" as const,
                            latest: "24.10.5",
                            versions: ["24.10.5", "24.10.4", "24.10.3", "24.10.2", "24.10.1", "24.10.0"],
                          },
                          {
                            branch: "SNAPSHOT",
                            label: "SNAPSHOT (Development — apk)",
                            package_manager: "apk" as const,
                            latest: "SNAPSHOT",
                            versions: ["SNAPSHOT"],
                          },
                        ]
                    ).map((b) => (
                      <option key={b.branch} value={b.branch}>
                        {b.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[11px] text-slate-400">
                    Exact Point Release
                  </label>
                  <select
                    value={draft.openwrtVersion}
                    onChange={(e) =>
                      setDraft((prev) => ({ ...prev, openwrtVersion: e.target.value }))
                    }
                    className="w-full rounded-lg border border-indigo-500/40 bg-slate-950 px-3 py-1.5 font-mono text-xs text-indigo-200"
                  >
                    {(
                      releaseBranches.find((b) => b.branch === draft.openwrtBranch)?.versions ?? [
                        draft.openwrtVersion,
                      ]
                    ).map((v, idx) => (
                      <option key={v} value={v}>
                        {v}
                        {idx === 0 && v !== "SNAPSHOT" ? " (Latest)" : ""}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Build Engine</label>
                <select
                  value={draft.engine}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, engine: e.target.value as BuildEngine }))
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="asu">OpenWrt ASU API v1 (Fast Remote)</option>
                  <option value="local_imagebuilder" disabled>
                    Local Docker ImageBuilder (Coming in Phase 5 — unavailable)
                  </option>
                </select>
                {draft.engine === "local_imagebuilder" && (
                  <p className="mt-1 text-[11px] text-amber-300">
                    Local ImageBuilder is unavailable; switch to OpenWrt ASU API v1 before building.
                  </p>
                )}
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Target / Subtarget</label>
                <input
                  value={draft.target}
                  onChange={(e) =>
                    setDraft((prev) => ({
                      ...prev,
                      target: e.target.value,
                      profileStatus: "unverified",
                      profileDefaultPackages: [],
                      defaultsCompleteness: "unknown",
                    }))
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Device Profile</label>
                <input
                  value={draft.profile}
                  onChange={(e) =>
                    setDraft((prev) => ({
                      ...prev,
                      profile: e.target.value,
                      profileStatus: "unverified",
                      profileDefaultPackages: [],
                      defaultsCompleteness: "unknown",
                    }))
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Role Baseline Preset</label>
                <select
                  value={draft.role ?? ""}
                  onChange={(e) => {
                    const nextRole = (e.target.value || null) as DeviceRole | null;
                    setDraft((prev) => applyRoleSelection(prev, nextRole, roles));
                  }}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="">None (Pure Custom)</option>
                  {roles.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.display_name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Device Flash (MB)</label>
                <input
                  type="number"
                  value={draft.deviceFlashMb ?? ""}
                  onChange={(e) =>
                    setDraft((prev) => ({
                      ...prev,
                      deviceFlashMb: e.target.value ? Number(e.target.value) : null,
                    }))
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
            </div>
            {profileLookup && (
              <div className="mt-3 flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs">
                <span className="text-slate-300">{profileLookup.detail}</span>
                <span
                  className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                    profileLookup.status === "verified"
                      ? "bg-emerald-500/20 text-emerald-300"
                      : profileLookup.status === "unsupported_in_release"
                        ? "bg-rose-500/20 text-rose-300"
                        : "bg-slate-800 text-slate-300"
                  }`}
                >
                  {profileLookup.status}
                </span>
              </div>
            )}
          </div>
        )}

        {/* 2. Network, IP, DNS & 802.1Q VLANs */}
        {section === "network" && (
          <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <h2 className="text-sm font-semibold text-slate-100">
              Network, IP Addressing &amp; 802.1Q VLANs
            </h2>
            <div className="grid gap-3 md:grid-cols-2">
              <div>
                <label className="mb-1 block text-xs text-slate-400">Hostname</label>
                <input
                  value={draft.hostname}
                  onChange={(e) => setDraft((prev) => ({ ...prev, hostname: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Timezone</label>
                <input
                  value={draft.timezone}
                  onChange={(e) => setDraft((prev) => ({ ...prev, timezone: e.target.value }))}
                  placeholder="UTC or America/Los_Angeles"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">LAN Protocol</label>
                <select
                  value={draft.lanProto}
                  onChange={(e) =>
                    setDraft((prev) => ({
                      ...prev,
                      lanProto: e.target.value as "static" | "dhcp",
                    }))
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="static">Static IP</option>
                  <option value="dhcp">DHCP Client</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">WAN Protocol</label>
                <select
                  value={draft.wanProto}
                  onChange={(e) =>
                    setDraft((prev) => ({
                      ...prev,
                      wanProto: e.target.value as "dhcp" | "pppoe" | "static",
                    }))
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="dhcp">DHCP</option>
                  <option value="pppoe">PPPoE</option>
                  <option value="static">Static</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">LAN IPv4 Address</label>
                <input
                  value={draft.lanIp}
                  onChange={(e) => setDraft((prev) => ({ ...prev, lanIp: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Subnet Mask</label>
                <input
                  value={draft.lanNetmask}
                  onChange={(e) => setDraft((prev) => ({ ...prev, lanNetmask: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Upstream Gateway</label>
                <input
                  value={draft.gateway}
                  onChange={(e) => setDraft((prev) => ({ ...prev, gateway: e.target.value }))}
                  placeholder="192.168.1.1"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Custom DNS Server</label>
                <input
                  value={draft.lanDns}
                  onChange={(e) => setDraft((prev) => ({ ...prev, lanDns: e.target.value }))}
                  placeholder="1.1.1.1"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
            </div>

            {/* Interactive 802.1Q VLAN Editor */}
            <div className="border-t border-slate-800 pt-4">
              <div className="mb-2 flex items-center justify-between">
                <span className="text-xs font-semibold text-slate-200">
                  802.1Q Bridge VLANs (Smart AP / Trunking)
                </span>
                <button
                  type="button"
                  onClick={() =>
                    setDraft((prev) => ({
                      ...prev,
                      vlans: [
                        ...prev.vlans,
                        { vlan_id: 30 + prev.vlans.length * 10, name: "iot", ports: ["lan1:t"] },
                      ],
                    }))
                  }
                  className="inline-flex items-center gap-1 rounded bg-slate-800 px-2 py-1 text-[11px] text-slate-200 hover:bg-slate-700"
                >
                  <Plus className="h-3 w-3" /> Add VLAN
                </button>
              </div>
              <div className="space-y-2">
                {draft.vlans.map((v, idx) => (
                  <div key={idx} className="grid grid-cols-12 items-center gap-2">
                    <input
                      type="number"
                      value={v.vlan_id}
                      onChange={(e) => {
                        const next = [...draft.vlans];
                        next[idx] = { ...v, vlan_id: Number(e.target.value) };
                        setDraft((prev) => ({ ...prev, vlans: next }));
                      }}
                      className="col-span-2 rounded border border-slate-700 bg-slate-950 px-2 py-1.5 font-mono text-xs text-slate-100"
                      placeholder="VLAN"
                    />
                    <input
                      value={v.name}
                      onChange={(e) => {
                        const next = [...draft.vlans];
                        next[idx] = { ...v, name: e.target.value };
                        setDraft((prev) => ({ ...prev, vlans: next }));
                      }}
                      className="col-span-3 rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
                      placeholder="Name"
                    />
                    <input
                      value={v.ports.join(", ")}
                      onChange={(e) => {
                        const next = [...draft.vlans];
                        next[idx] = {
                          ...v,
                          ports: e.target.value
                            .split(",")
                            .map((s) => s.trim())
                            .filter(Boolean),
                        };
                        setDraft((prev) => ({ ...prev, vlans: next }));
                      }}
                      className="col-span-6 rounded border border-slate-700 bg-slate-950 px-2 py-1.5 font-mono text-xs text-slate-100"
                      placeholder="lan1:t, lan2:u*"
                    />
                    <button
                      type="button"
                      onClick={() =>
                        setDraft((prev) => ({
                          ...prev,
                          vlans: prev.vlans.filter((_, i) => i !== idx),
                        }))
                      }
                      className="col-span-1 flex justify-center text-slate-500 hover:text-rose-400"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}

        {/* 3. Wireless, Mesh & Disabled Services */}
        {section === "wireless" && (
          <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <h2 className="text-sm font-semibold text-slate-100">
              Wireless, Legacy Security, Mesh &amp; Init Services
            </h2>
            <div className="grid gap-3 md:grid-cols-2">
              <div>
                <label className="mb-1 block text-xs text-slate-400">Country Code</label>
                <input
                  value={draft.countryCode}
                  maxLength={2}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, countryCode: e.target.value.toUpperCase() }))
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs uppercase text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Wi-Fi SSID</label>
                <input
                  value={draft.ssid}
                  onChange={(e) => setDraft((prev) => ({ ...prev, ssid: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Security Mode</label>
                <select
                  value={draft.wifiEncryption}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, wifiEncryption: e.target.value }))
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  {WIFI_SECURITY_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Wi-Fi Key</label>
                <SecretInput
                  disabled={!selectedSecurity?.requiresKey}
                  value={selectedSecurity?.requiresKey ? draft.wifiKey : ""}
                  onChange={(val) => setDraft((prev) => ({ ...prev, wifiKey: val }))}
                  placeholder={selectedSecurity?.requiresKey ? "Passphrase" : "Open (no key)"}
                  className="text-xs"
                  ariaLabel="Reveal Wi-Fi key"
                />
              </div>
            </div>

            {(selectedSecurity?.legacy || selectedSecurity?.insecure) && (
              <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-950/30 p-2.5 text-xs text-amber-200">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
                <span>
                  Legacy/Open wireless security selected. Use only for isolated guest or legacy-device SSIDs.
                </span>
              </div>
            )}

            <div className="flex flex-wrap gap-4 text-xs text-slate-300">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={draft.fastRoaming}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, fastRoaming: e.target.checked }))
                  }
                />
                802.11r Fast Roaming
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={draft.guestIsolate}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, guestIsolate: e.target.checked }))
                  }
                />
                Client Isolation (Guest AP)
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={draft.useBatmanAdv}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, useBatmanAdv: e.target.checked }))
                  }
                />
                Enable `batman-adv` (`bat0`)
              </label>
            </div>

            <div className="grid gap-3 border-t border-slate-800 pt-3 md:grid-cols-2">
              <div>
                <label className="mb-1 block text-xs text-slate-400">802.11s Mesh ID</label>
                <input
                  value={draft.meshId}
                  onChange={(e) => setDraft((prev) => ({ ...prev, meshId: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Mesh SAE Key</label>
                <SecretInput
                  value={draft.meshKey}
                  onChange={(val) => setDraft((prev) => ({ ...prev, meshKey: val }))}
                  className="text-xs"
                  ariaLabel="Reveal mesh SAE key"
                />
              </div>
            </div>

            <div className="border-t border-slate-800 pt-3">
              {(() => {
                const effectiveDisabled = getEffectiveDisabledServices(
                  draft.role,
                  roles,
                  draft.disabledServicesOverride
                );
                const isOverridden = draft.disabledServicesOverride !== null;
                return (
                  <>
                    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-semibold text-slate-300">
                          Disabled Init Services on First Boot
                        </span>
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                            isOverridden
                              ? "bg-amber-500/20 text-amber-200"
                              : "bg-emerald-500/20 text-emerald-300"
                          }`}
                        >
                          {isOverridden ? "Custom Override" : "Using Role Defaults"}
                        </span>
                      </div>
                      {isOverridden && (
                        <button
                          type="button"
                          onClick={() =>
                            setDraft((prev) => ({
                              ...prev,
                              disabledServicesOverride: null,
                            }))
                          }
                          className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-[11px] text-slate-300 hover:bg-slate-800"
                        >
                          Reset to Role Defaults
                        </button>
                      )}
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {COMMON_SERVICES.map((svc) => {
                        const disabled = effectiveDisabled.includes(svc);
                        return (
                          <button
                            key={svc}
                            type="button"
                            onClick={() => toggleDisabledService(svc)}
                            className={`rounded-lg border px-2.5 py-1 font-mono text-xs transition ${
                              disabled
                                ? "border-amber-500/50 bg-amber-500/15 text-amber-200"
                                : "border-slate-800 bg-slate-950 text-slate-400 hover:border-slate-700"
                            }`}
                          >
                            {disabled ? `Disabled: ${svc}` : `Enabled: ${svc}`}
                          </button>
                        );
                      })}
                    </div>
                  </>
                );
              })()}
            </div>
          </div>
        )}

        {/* 4. Adoption & SSH */}
        {section === "adoption" && (
          <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-slate-100">
                Fleet Adoption &amp; Root SSH Access
              </h2>
              <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-indigo-500/50">
                <input
                  type="checkbox"
                  checked={draft.adoptionEnabled}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, adoptionEnabled: e.target.checked }))
                  }
                />
                Enable Fleet Adoption
              </label>
            </div>
            <div className="grid gap-3 md:grid-cols-2">
              <div className={draft.adoptionEnabled ? "" : "opacity-45"}>
                <label className="mb-1 block text-xs text-slate-400">Site</label>
                <select
                  disabled={!draft.adoptionEnabled}
                  value={draft.siteId}
                  onChange={(e) => {
                    const nextSiteId = e.target.value;
                    const chosen = sites.find((s) => s.id === nextSiteId);
                    setDraft((prev) => ({
                      ...prev,
                      adoptionEnabled: true,
                      siteId: nextSiteId,
                      controllerUrl: chosen?.controller_url ?? prev.controllerUrl,
                      countryCode: chosen?.country_code ?? prev.countryCode,
                      timezone: chosen?.timezone ?? prev.timezone,
                      autoAdopt: chosen?.auto_adopt ?? prev.autoAdopt,
                      enrollmentToken: chosen ? "" : prev.enrollmentToken,
                    }));
                    loadSiteToken(nextSiteId);
                  }}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 disabled:cursor-not-allowed"
                >
                  <option value="">(Manual Controller URL)</option>
                  {sites.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name} ({s.controller_url})
                    </option>
                  ))}
                </select>
              </div>
              <div className={draft.adoptionEnabled ? "" : "opacity-45"}>
                <label className="mb-1 block text-xs text-slate-400">Controller URL</label>
                <input
                  disabled={!draft.adoptionEnabled}
                  value={draft.controllerUrl}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, controllerUrl: e.target.value }))
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 disabled:cursor-not-allowed"
                />
              </div>
              <div className={`md:col-span-2 ${draft.adoptionEnabled ? "" : "opacity-45"}`}>
                <div className="mb-1 flex items-center justify-between">
                  <label className="block text-xs text-slate-400">
                    Site Enrollment Token
                  </label>
                  {draft.siteId && draft.adoptionEnabled && (
                    <button
                      type="button"
                      disabled={siteTokenLoading}
                      onClick={() => loadSiteToken(draft.siteId)}
                      className="font-mono text-[10px] text-indigo-300 hover:text-indigo-200 disabled:opacity-40"
                    >
                      {siteTokenLoading ? "Loading token..." : "Pull from site"}
                    </button>
                  )}
                </div>
                <SecretInput
                  disabled={!draft.adoptionEnabled}
                  value={draft.enrollmentToken}
                  onChange={(val) => {
                    setSiteTokenNotice(null);
                    setDraft((prev) => ({ ...prev, enrollmentToken: val }));
                  }}
                  placeholder={
                    siteTokenLoading
                      ? "Loading enrollment token from selected site..."
                      : "Auto-loaded when you select a site, or paste manually"
                  }
                  className="font-mono text-xs"
                  ariaLabel="Reveal site enrollment token"
                />
                {siteTokenError ? (
                  <p className="mt-1 text-[11px] text-amber-300">{siteTokenError}</p>
                ) : siteTokenNotice ? (
                  <p className="mt-1 text-[11px] text-emerald-300">{siteTokenNotice}</p>
                ) : null}
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Router Admin Username</label>
                <input
                  value={draft.adminUsername}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, adminUsername: e.target.value }))
                  }
                  placeholder="root"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Router Admin Password</label>
                <SecretInput
                  value={draft.adminPassword}
                  onChange={(val) => setDraft((prev) => ({ ...prev, adminPassword: val }))}
                  placeholder="Router LuCI/SSH password"
                  className="text-xs"
                  ariaLabel="Reveal router admin password"
                />
              </div>
              <div className="md:col-span-2">
                <label className="mb-1 block text-xs text-slate-400">
                  Root SSH Authorized Key
                </label>
                <SecretInput
                  value={draft.sshAuthorizedKey}
                  onChange={(val) => setDraft((prev) => ({ ...prev, sshAuthorizedKey: val }))}
                  placeholder="ssh-ed25519 AAAA..."
                  className="font-mono text-xs"
                  ariaLabel="Reveal SSH authorized key"
                />
              </div>
            </div>
            <label
              className={`flex items-center gap-2 text-xs text-slate-300 ${
                draft.adoptionEnabled ? "" : "opacity-45"
              }`}
            >
              <input
                type="checkbox"
                disabled={!draft.adoptionEnabled}
                checked={draft.autoAdopt}
                onChange={(e) => setDraft((prev) => ({ ...prev, autoAdopt: e.target.checked }))}
              />
              Auto-adopt device on first check-in
            </label>
          </div>
        )}

        {/* 5. Package Selector */}
        {section === "packages" && (
          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <h2 className="text-sm font-semibold text-slate-100">
              Individual Package Selection &amp; Exclusions
            </h2>
            <p className="mt-0.5 text-xs text-slate-400">
              Add packages directly or prefix with <code className="text-amber-300">-</code> to explicitly exclude a base package. Conflicts update live on the right.
            </p>

            <form
              onSubmit={(e) => {
                e.preventDefault();
                addPackage(customPkg);
                setCustomPkg("");
              }}
              className="mt-3 flex gap-2"
            >
              <input
                value={customPkg}
                onChange={(e) => setCustomPkg(e.target.value)}
                placeholder="Package name (e.g. dnsmasq-full or -odhcpd-ipv6only)"
                className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
              />
              <button
                type="submit"
                className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-2 text-xs font-medium text-white hover:bg-indigo-500"
              >
                <Plus className="h-3.5 w-3.5" /> Add
              </button>
            </form>

            {(draft.addPackages.length > 0 || draft.removePackages.length > 0) && (
              <div className="mt-3 flex flex-wrap gap-1.5">
                {draft.addPackages.map((pkg) => (
                  <span
                    key={`add-${pkg}`}
                    className="inline-flex items-center gap-1 rounded-full bg-sky-500/20 px-2.5 py-0.5 font-mono text-xs text-sky-200"
                  >
                    +{pkg}
                    <button
                      type="button"
                      onClick={() => removeFromAdds(pkg)}
                      className="hover:text-white"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))}
                {draft.removePackages.map((pkg) => (
                  <span
                    key={`rem-${pkg}`}
                    className="inline-flex items-center gap-1 rounded-full bg-amber-500/20 px-2.5 py-0.5 font-mono text-xs text-amber-200"
                  >
                    -{pkg}
                    <button
                      type="button"
                      onClick={() => removeFromRemoves(pkg)}
                      className="hover:text-white"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))}
              </div>
            )}

            <div className="mt-4 space-y-3">
              {Object.entries(CATALOG_GROUPS).map(([group, pkgs]) => (
                <div key={group}>
                  <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                    {group}
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {pkgs.map((pkg) => {
                      const active = draft.addPackages.includes(pkg);
                      return (
                        <button
                          key={pkg}
                          type="button"
                          onClick={() => (active ? removeFromAdds(pkg) : addPackage(pkg))}
                          className={`rounded border px-2 py-1 font-mono text-[11px] transition ${
                            active
                              ? "border-sky-500 bg-sky-500/20 text-sky-200"
                              : "border-slate-800 bg-slate-950 text-slate-300 hover:border-slate-600"
                          }`}
                        >
                          {active ? `✓ ${pkg}` : `+ ${pkg}`}
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* 6. Raw UCI Defaults Script Editor */}
        {section === "uci" && (
          <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            {(() => {
              const isCustomMode = draft.useCustomUciOverride;
              const hasCustomScript = Boolean(draft.customUciDefaults?.trim());
              const isStale = Boolean(
                isCustomMode &&
                  draft.customUciSnapshotKey !== null &&
                  draft.customUciSnapshotKey !== computeSettingsFingerprint(draft)
              );
              const displayedBytes = isCustomMode
                ? new TextEncoder().encode(draft.customUciDefaults ?? "").length
                : generatedUciBytes;
              return (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <h2 className="text-sm font-semibold text-slate-100">
                          First-Boot Script (/etc/uci-defaults/99-forge-bootstrap)
                        </h2>
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                            isCustomMode
                              ? "bg-amber-500/20 text-amber-200"
                              : "bg-emerald-500/20 text-emerald-300"
                          }`}
                        >
                          {isCustomMode
                            ? hasCustomScript
                              ? "Submitting: Custom Override"
                              : "Custom Override (Empty Fallback)"
                            : "Submitting: Auto-Generated"}
                        </span>
                      </div>
                      <p className="mt-0.5 text-xs text-slate-400">
                        {displayedBytes !== null
                          ? `${displayedBytes} UTF-8 bytes / 20480 ASU max${
                              !isCustomMode && generatedUciFits === false ? " (exceeds ASU limit!)" : ""
                            }`
                          : "Auto-generated from Network/Wi-Fi/Role/Adoption settings on build unless you enable Custom Override."}
                      </p>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        onClick={handleRefreshUci}
                        disabled={uciLoading}
                        className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-800"
                      >
                        <RefreshCw className={`h-3 w-3 ${uciLoading ? "animate-spin" : ""}`} />
                        Generate From Settings
                      </button>
                      {!isCustomMode ? (
                        <button
                          type="button"
                          onClick={handleEditAsCustomOverride}
                          className="rounded border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1 text-xs font-medium text-indigo-200 hover:bg-indigo-500/25"
                        >
                          Edit as Custom Override
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={handleRevertToAutoGenerated}
                          className="rounded border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-xs font-medium text-amber-200 hover:bg-amber-500/25"
                        >
                          Revert to Auto-Generated
                        </button>
                      )}
                    </div>
                  </div>

                  {isStale && (
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-950/40 px-3 py-2 text-xs text-amber-200">
                      <span>
                        Warning: Role, network, Wi-Fi, or credentials changed after this custom override was branched. Changes above will not affect the image until you revert.
                      </span>
                      <button
                        type="button"
                        onClick={handleRevertToAutoGenerated}
                        className="rounded border border-amber-400/50 bg-amber-500/20 px-2 py-0.5 text-[11px] font-semibold text-amber-100 hover:bg-amber-500/30"
                      >
                        Revert to Auto-Generated
                      </button>
                    </div>
                  )}

                  {isCustomMode ? (
                    <textarea
                      rows={12}
                      value={draft.customUciDefaults ?? ""}
                      onChange={(e) =>
                        setDraft((prev) => ({
                          ...prev,
                          useCustomUciOverride: true,
                          customUciDefaults: e.target.value,
                        }))
                      }
                      placeholder="# Custom /etc/uci-defaults/99-forge-bootstrap script..."
                      className="w-full rounded-lg border border-amber-500/40 bg-slate-950 p-3 font-mono text-xs text-amber-200 focus:border-amber-400 focus:outline-none"
                    />
                  ) : (
                    <textarea
                      readOnly
                      rows={12}
                      value={generatedUciPreview ?? ""}
                      placeholder="# Click 'Generate From Settings' to preview the auto-generated script (submitted automatically from current settings on build)..."
                      className="w-full rounded-lg border border-slate-800 bg-slate-950/80 p-3 font-mono text-xs text-emerald-300/90 focus:outline-none"
                    />
                  )}
                </>
              );
            })()}
          </div>
        )}
      </div>

      {/* Right Column: Live Conflict Diff Panel + Build Progress */}
      <div className="space-y-4 xl:col-span-5">
        {(() => {
          const isCustomMode = draft.useCustomUciOverride;
          const hasCustomScript = Boolean(draft.customUciDefaults?.trim());
          const isStale = Boolean(
            isCustomMode &&
              draft.customUciSnapshotKey !== null &&
              draft.customUciSnapshotKey !== computeSettingsFingerprint(draft)
          );
          return (
            <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-900/70 px-4 py-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-slate-400">First-Boot Script Source</span>
                <span
                  className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                    isCustomMode
                      ? "bg-amber-500/20 text-amber-200"
                      : "bg-emerald-500/20 text-emerald-300"
                  }`}
                >
                  {isCustomMode
                    ? hasCustomScript
                      ? "Submitting: Custom Override"
                      : "Custom Override (Empty Fallback)"
                    : "Submitting: Auto-Generated"}
                </span>
              </div>
              {isStale && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-950/40 px-2.5 py-1.5 text-[11px] text-amber-200">
                  <span>Custom override predates latest settings edits.</span>
                  <button
                    type="button"
                    onClick={handleRevertToAutoGenerated}
                    className="font-semibold underline hover:text-amber-100"
                  >
                    Revert to Auto-Generated
                  </button>
                </div>
              )}
            </div>
          );
        })()}

        <ConflictDiffPanel
          resolution={resolution}
          loading={resolving}
          onResolveHardConflict={handleResolveHardConflict}
        />

        {error && (
          <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 p-3 text-xs text-rose-300">
            {error}
          </div>
        )}

        {activeBuild && (
          <BuildProgressCard build={activeBuild} onUpdated={onBuildUpdated} />
        )}

        <button
          type="button"
          disabled={building || (resolution !== null && !resolution.can_build)}
          onClick={() => setShowBuildModal(true)}
          className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-indigo-600 px-5 py-3 text-sm font-semibold text-white shadow-lg shadow-indigo-500/20 hover:bg-indigo-500 disabled:opacity-50"
        >
          <Rocket className="h-4 w-4" />
          {building ? "Starting Advanced Build..." : "Build Custom Firmware"}
        </button>

        <BuildOptionsModal
          open={showBuildModal}
          targetLabel={draft.deviceLabel || draft.profile}
          onConfirm={handleConfirmBuild}
          onCancel={() => setShowBuildModal(false)}
        />
      </div>
    </div>
  );
}
