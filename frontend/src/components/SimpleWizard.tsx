import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Check,
  Cpu,
  Lock,
  Network,
  Radio,
  RefreshCw,
  Rocket,
  Router,
  Search,
  Server,
  Sliders,
  Wifi,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  createBuild,
  generateUci,
  getAsuReleases,
  getEffectiveAddPackages,
  getSiteEnrollmentToken,
  getTohStatus,
  isBatmanAdvEnabled,
  resolveAsuProfile,
  resolvePackages,
  searchToh,
  syncToh,
} from "../api/client";
import {
  WIFI_SECURITY_OPTIONS,
  type BuilderDraftState,
  type DeviceRole,
  type FirmwareBuild,
  type PackageResolveResponse,
  type ProfileLookupResponse,
  type ReleaseBranch,
  type RolePreset,
  type Site,
  type TohDevice,
  type TohStatusResponse,
  type UciGenerateResponse,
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
  step: number;
  setStep: React.Dispatch<React.SetStateAction<number>>;
  maxUnlockedStep: number;
  setMaxUnlockedStep: React.Dispatch<React.SetStateAction<number>>;
  onSwitchToAdvanced: () => void;
  onBuildCreated: (build: FirmwareBuild) => void;
  onBuildUpdated: (build: FirmwareBuild) => void;
}

const STEPS = [
  { id: 1, label: "Role", icon: Router },
  { id: 2, label: "Hardware", icon: Cpu },
  { id: 3, label: "Network & Wi-Fi", icon: Wifi },
  { id: 4, label: "Adoption", icon: Server },
  { id: 5, label: "Review & Build", icon: Rocket },
];

const QUICK_HARDWARE = [
  {
    label: "Cudy WR3000S v1 (MT7981BA)",
    target: "mediatek/filogic",
    profile: "cudy_wr3000s-v1",
    flashMb: 128,
    warnings: [
      "Hardware revision notice: late-2025 Cudy 3000-series units with F50L1G41LC SPI-NAND flash require OpenWrt >= 24.10.5.",
    ],
  },
  {
    label: "Cudy RE3000 v1 (MT7981BA)",
    target: "mediatek/filogic",
    profile: "cudy_re3000-v1",
    flashMb: 16,
    warnings: [
      "Hardware revision notice: late-2025 Cudy 3000-series units with F50L1G41LC SPI-NAND flash require OpenWrt >= 24.10.5.",
    ],
  },
  {
    label: "TP-Link Archer C7 v5",
    target: "ath79/generic",
    profile: "tplink_archer-c7-v5",
    flashMb: 16,
    warnings: [],
  },
  {
    label: "Generic x86/64 (QEMU / PC)",
    target: "x86/64",
    profile: "generic",
    flashMb: 128,
    warnings: [],
  },
];

const IPV4_RE = /^(\d{1,3}\.){3}\d{1,3}$/;

function validateStep(stepNum: number, draft: BuilderDraftState): string | null {
  if (stepNum === 1) {
    if (!draft.role) return "Please select a device role to continue.";
    return null;
  }
  if (stepNum === 2) {
    const targetParts = draft.target.trim().split("/").filter(Boolean);
    if (targetParts.length !== 2) {
      return "Hardware target/subtarget must be in 'target/subtarget' format (e.g. mediatek/filogic).";
    }
    if (draft.profileStatus === "ambiguous" && !draft.profile.trim()) {
      return "Multiple installation layouts match this hardware — choose a specific variant below.";
    }
    if (draft.profileStatus === "unsupported_in_release") {
      return `Profile '${draft.profile || draft.deviceLabel}' is not supported in OpenWrt ${draft.openwrtVersion}. Select a supported variant or switch release.`;
    }
    if (!draft.profile.trim()) return "Device ASU profile ID is required (e.g. cudy_wr3000s-v1).";
    if (!draft.openwrtVersion.trim()) return "Select an OpenWrt release version.";
    return null;
  }
  if (stepNum === 3) {
    if (draft.lanProto === "static" && !IPV4_RE.test(draft.lanIp.trim())) {
      return "Enter a valid IPv4 address for LAN IP (e.g. 192.168.1.1).";
    }
    if (draft.ssid.trim()) {
      const sec = WIFI_SECURITY_OPTIONS.find((o) => o.value === draft.wifiEncryption);
      if (sec?.requiresKey) {
        if (draft.wifiEncryption === "wep+open") {
          const len = draft.wifiKey.trim().length;
          if (![5, 10, 13, 26].includes(len)) {
            return "WEP Legacy key must be 5 or 13 ASCII chars (or 10/26 hex chars).";
          }
        } else if (draft.wifiKey.trim().length < 8) {
          return "Wi-Fi passphrase must be at least 8 characters (or select Open encryption).";
        }
      }
    }
    if (draft.role === "mesh_node" || draft.role === "mesh_router") {
      if (!draft.meshId.trim()) return "802.11s Mesh ID is required for mesh roles.";
      if (draft.meshKey.trim().length < 8) {
        return "Mesh SAE Key must be at least 8 characters.";
      }
    }
    return null;
  }
  if (stepNum === 4) {
    if (!draft.hostname.trim()) return "Device hostname is required.";
    if (
      draft.adoptionEnabled &&
      draft.controllerUrl.trim() &&
      !/^https?:\/\/.+/.test(draft.controllerUrl.trim())
    ) {
      return "Controller URL must start with http:// or https://.";
    }
    return null;
  }
  return null;
}

function roleIcon(role: DeviceRole) {
  switch (role) {
    case "router":
      return <Router className="h-5 w-5 text-indigo-400" />;
    case "dumb_ap":
      return <Wifi className="h-5 w-5 text-sky-400" />;
    case "smart_ap":
      return <Network className="h-5 w-5 text-emerald-400" />;
    case "mesh_node":
      return <Radio className="h-5 w-5 text-amber-400" />;
    case "mesh_router":
      return <Radio className="h-5 w-5 text-purple-400" />;
  }
}

export function SimpleWizard({
  draft,
  setDraft,
  roles,
  sites,
  step,
  setStep,
  maxUnlockedStep,
  setMaxUnlockedStep,
  onSwitchToAdvanced,
  onBuildCreated,
  onBuildUpdated,
}: Props) {
  const [stepError, setStepError] = useState<string | null>(null);

  // Step 2 ToH autocomplete + cache status + ASU release branches
  const [tohQuery, setTohQuery] = useState("");
  const [tohFocused, setTohFocused] = useState(false);
  const [tohResults, setTohResults] = useState<TohDevice[]>([]);
  const [tohStatus, setTohStatus] = useState<TohStatusResponse | null>(null);
  const [syncingToh, setSyncingToh] = useState(false);
  const [syncMessage, setSyncMessage] = useState<string | null>(null);
  const [releaseBranches, setReleaseBranches] = useState<ReleaseBranch[]>([]);
  const [refreshingReleases, setRefreshingReleases] = useState(false);
  const [selectedHwMeta, setSelectedHwMeta] = useState<{
    brand: string;
    model: string;
    version: string;
  } | null>(null);
  const [profileLookup, setProfileLookup] = useState<ProfileLookupResponse | null>(null);
  const [validatingProfile, setValidatingProfile] = useState(false);

  // Step 4 auto-load site enrollment token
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
    if (step === 4 && draft.adoptionEnabled && draft.siteId && !draft.enrollmentToken) {
      loadSiteToken(draft.siteId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, draft.adoptionEnabled, draft.siteId]);

  // Step 5 review & live build
  const [resolution, setResolution] = useState<PackageResolveResponse | null>(null);
  const [resolving, setResolving] = useState(false);
  const [uciPreview, setUciPreview] = useState<UciGenerateResponse | null>(null);
  const [building, setBuilding] = useState(false);
  const [buildError, setBuildError] = useState<string | null>(null);
  const [activeBuild, setActiveBuild] = useState<FirmwareBuild | null>(null);
  const [showBuildModal, setShowBuildModal] = useState(false);

  useEffect(() => {
    setStepError(null);
  }, [step]);

  useEffect(() => {
    if (step !== 2) return;
    getTohStatus().then(setTohStatus).catch(() => {});
    getAsuReleases(false)
      .then((res) => setReleaseBranches(res.branches))
      .catch(() => {});
  }, [step]);

  async function handleRefreshReleases() {
    setRefreshingReleases(true);
    try {
      const res = await getAsuReleases(true);
      setReleaseBranches(res.branches);
    } catch {
      // Keep existing cached release list on transient network error
    } finally {
      setRefreshingReleases(false);
    }
  }

  // Debounced live autocomplete for Step 2
  useEffect(() => {
    if (step !== 2) return;
    let active = true;
    const timer = window.setTimeout(() => {
      searchToh(tohQuery)
        .then((res) => {
          if (!active) return;
          setTohResults(res.matches);
        })
        .catch(() => {});
    }, 150);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [step, tohQuery]);

  // Validate selected hardware profile against the chosen OpenWrt release
  useEffect(() => {
    if (step !== 2) return;
    const targetParts = draft.target.trim().split("/").filter(Boolean);
    if (targetParts.length !== 2 || !draft.openwrtVersion.trim()) return;
    if (!draft.profile.trim() && !selectedHwMeta) return;

    let active = true;
    const timer = window.setTimeout(() => {
      setValidatingProfile(true);
      resolveAsuProfile({
        version: draft.openwrtVersion,
        target: draft.target.trim(),
        profile: draft.profile.trim(),
        brand: selectedHwMeta?.brand,
        model: selectedHwMeta?.model,
        revision: selectedHwMeta?.version,
      })
        .then((res) => {
          if (!active) return;
          setProfileLookup(res);
          setDraft((prev) => {
            if (res.status === "verified") {
              const nextProfile = res.profile || prev.profile;
              const nextDefaults = res.default_packages;
              const nextComp = nextDefaults.length > 0 ? "complete" : prev.defaultsCompleteness;
              if (
                prev.profile === nextProfile &&
                prev.profileStatus === "verified" &&
                prev.defaultsCompleteness === nextComp &&
                prev.profileDefaultPackages.length === nextDefaults.length
              ) {
                return prev;
              }
              return {
                ...prev,
                profile: nextProfile,
                profileStatus: "verified",
                candidateProfiles: [],
                profileDefaultPackages: nextDefaults,
                defaultsCompleteness: nextComp,
              };
            }
            if (res.status === "ambiguous") {
              return {
                ...prev,
                profileStatus: "ambiguous",
                candidateProfiles: res.candidates,
                profileDefaultPackages: [],
                defaultsCompleteness: "unknown",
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
            // offline_unverified: preserve local ambiguous choices if present
            return {
              ...prev,
              profileStatus: prev.profileStatus === "ambiguous" ? "ambiguous" : "offline_unverified",
            };
          });
        })
        .catch(() => {})
        .finally(() => {
          if (active) setValidatingProfile(false);
        });
    }, 200);

    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [step, draft.openwrtVersion, draft.target, draft.profile, selectedHwMeta, setDraft]);

  useEffect(() => {
    if (step !== 5) return;
    let active = true;
    setResolving(true);
    setBuildError(null);

    const effectiveAdds = getEffectiveAddPackages(draft);

    Promise.all([
      resolvePackages({
        openwrt_version: draft.openwrtVersion,
        target: draft.target,
        profile: draft.profile,
        role: draft.role,
        profile_default_packages: draft.profileDefaultPackages,
        defaults_completeness: draft.defaultsCompleteness,
        use_batman_adv: isBatmanAdvEnabled(draft),
        add_packages: effectiveAdds,
        remove_packages: draft.removePackages,
        device_flash_mb: draft.deviceFlashMb,
        diff_packages: true,
      }),
      generateUci(draft),
    ])
      .then(([res, uci]) => {
        if (!active) return;
        setResolution(res);
        setUciPreview(uci);
      })
      .catch((err) => {
        if (active) {
          setResolution(null);
          setUciPreview(null);
          setBuildError(err instanceof Error ? err.message : "Resolution failed");
        }
      })
      .finally(() => {
        if (active) setResolving(false);
      });

    return () => {
      active = false;
    };
  }, [step, draft]);

  async function handleSyncToh() {
    setSyncingToh(true);
    setSyncMessage(null);
    try {
      const diff = await syncToh(false);
      setSyncMessage(
        diff.status === "up_to_date"
          ? `Local ToH cache is already up to date (${diff.total} devices, 0 new).`
          : `Incremental sync complete: +${diff.added} added, ${diff.updated} updated (${diff.total} total cached).`
      );
      const [statusResp, searchResp] = await Promise.all([
        getTohStatus(),
        searchToh(tohQuery),
      ]);
      setTohStatus(statusResp);
      setTohResults(searchResp.matches);
    } catch (err) {
      setSyncMessage(
        err instanceof Error ? `Sync failed: ${err.message}` : "Failed to reach OpenWrt ToH."
      );
    } finally {
      setSyncingToh(false);
    }
  }

  function selectTohDevice(dev: TohDevice) {
    const label = `${dev.brand} ${dev.model} ${dev.version}`.trim();
    setSelectedHwMeta({ brand: dev.brand, model: dev.model, version: dev.version });
    setProfileLookup(null);
    setDraft((prev) => ({
      ...prev,
      target: dev.subtarget ? `${dev.target}/${dev.subtarget}` : dev.target,
      profile: dev.asu_profile || "",
      profileStatus: dev.profile_status ?? "unverified",
      candidateProfiles: dev.candidate_profiles ?? [],
      profileDefaultPackages: [],
      defaultsCompleteness: "unknown",
      deviceLabel: label,
      deviceFlashMb: dev.flash_mb,
      hardwareWarnings: dev.warnings,
    }));
    setTohQuery(label);
    setTohFocused(false);
  }

  function handleNextStep() {
    const err = validateStep(step, draft);
    if (err) {
      setStepError(err);
      return;
    }
    setStepError(null);
    const next = Math.min(5, step + 1);
    setMaxUnlockedStep((prev) => Math.max(prev, next));
    setStep(next);
  }

  async function handleConfirmBuild(selectedImageTypes: string[]) {
    setShowBuildModal(false);
    setBuilding(true);
    setBuildError(null);
    try {
      const created = await createBuild(draft, "simple", selectedImageTypes);
      setActiveBuild(created);
      onBuildCreated(created);
    } catch (err) {
      setBuildError(err instanceof Error ? err.message : "Build request failed");
    } finally {
      setBuilding(false);
    }
  }

  const isMesh = draft.role === "mesh_node" || draft.role === "mesh_router";
  const isRouter = draft.role === "router" || draft.role === "mesh_router";
  const selectedSecurity = WIFI_SECURITY_OPTIONS.find(
    (o) => o.value === draft.wifiEncryption
  );

  return (
    <div className="space-y-6">
      {/* Guarded 5-Step Stepper */}
      <div className="grid grid-cols-5 gap-2">
        {STEPS.map((s) => {
          const Icon = s.icon;
          const isCurrent = step === s.id;
          const isDone = s.id < maxUnlockedStep && s.id !== step;
          const isLocked = s.id > maxUnlockedStep;
          return (
            <button
              key={s.id}
              type="button"
              disabled={isLocked}
              onClick={() => {
                if (!isLocked) setStep(s.id);
              }}
              title={isLocked ? "Complete the current step first" : `Go to Step ${s.id}`}
              className={`flex items-center gap-2.5 rounded-xl border px-3 py-2.5 text-left transition ${
                isCurrent
                  ? "border-indigo-500 bg-indigo-500/15 text-indigo-200"
                  : isLocked
                    ? "cursor-not-allowed border-slate-800/60 bg-slate-900/30 text-slate-600 opacity-60"
                    : isDone
                      ? "border-emerald-500/30 bg-slate-900/70 text-emerald-300 hover:border-emerald-500/50"
                      : "border-slate-800 bg-slate-900/60 text-slate-300 hover:border-slate-700"
              }`}
            >
              <span
                className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${
                  isCurrent
                    ? "bg-indigo-500 text-white"
                    : isLocked
                      ? "bg-slate-800/80 text-slate-600"
                      : isDone
                        ? "bg-emerald-500/20 text-emerald-300"
                        : "bg-slate-800 text-slate-300"
                }`}
              >
                {isLocked ? (
                  <Lock className="h-3 w-3" />
                ) : isDone ? (
                  <Check className="h-3.5 w-3.5" />
                ) : (
                  s.id
                )}
              </span>
              <div className="min-w-0">
                <div className="truncate text-xs font-semibold">{s.label}</div>
              </div>
              <Icon className="ml-auto hidden h-4 w-4 opacity-60 lg:block" />
            </button>
          );
        })}
      </div>

      {stepError && (
        <div className="flex items-center gap-2 rounded-lg border border-rose-500/40 bg-rose-950/30 px-4 py-2.5 text-xs text-rose-200">
          <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400" />
          <span>{stepError}</span>
        </div>
      )}

      {/* Step 1: Role Selection */}
      {step === 1 && (
        <div className="space-y-4">
          <div>
            <h2 className="text-lg font-semibold text-slate-100">
              Step 1: Choose Device Role
            </h2>
            <p className="text-sm text-slate-400">
              Select how this OpenWrt device will operate in your fleet. Packages, conflicts, and UCI defaults are pre-configured automatically.
            </p>
          </div>
          <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3">
            {roles.map((r) => {
              const selected = draft.role === r.id;
              return (
                <button
                  key={r.id}
                  type="button"
                  onClick={() =>
                    setDraft((prev) => applyRoleSelection(prev, r.id, roles))
                  }
                  className={`flex flex-col justify-between rounded-xl border p-4 text-left transition ${
                    selected
                      ? "border-indigo-500 bg-indigo-500/10 ring-1 ring-indigo-500"
                      : "border-slate-800 bg-slate-900/70 hover:border-slate-700"
                  }`}
                >
                  <div>
                    <div className="flex items-center justify-between">
                      {roleIcon(r.id)}
                      {selected && (
                        <span className="rounded-full bg-indigo-500 px-2 py-0.5 text-[10px] font-semibold text-white">
                          Selected
                        </span>
                      )}
                    </div>
                    <h3 className="mt-3 text-sm font-semibold text-slate-100">
                      {r.display_name}
                    </h3>
                    <p className="mt-1 text-xs text-slate-400">{r.summary}</p>
                  </div>
                  <div className="mt-4 flex flex-wrap gap-1.5 border-t border-slate-800 pt-3">
                    {r.routing_enabled && (
                      <span className="rounded bg-indigo-500/20 px-1.5 py-0.5 text-[10px] text-indigo-300">
                        NAT + DHCP
                      </span>
                    )}
                    {r.vlan_aware && (
                      <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] text-emerald-300">
                        802.1Q VLANs
                      </span>
                    )}
                    {r.mesh_enabled && (
                      <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] text-amber-300">
                        802.11s SAE Mesh
                      </span>
                    )}
                    {!r.routing_enabled && (
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                        Bridged L2
                      </span>
                    )}
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {/* Step 2: Hardware & Release with Live Autocomplete + Incremental ToH Cache */}
      {step === 2 && (
        <div className="space-y-5 rounded-xl border border-slate-800 bg-slate-900/70 p-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-lg font-semibold text-slate-100">
                Step 2: Hardware Target &amp; OpenWrt Release
              </h2>
              <p className="text-xs text-slate-400">
                Local ToH Cache:{" "}
                <span className="font-mono text-indigo-300">
                  {tohStatus?.total_cached ?? tohResults.length} devices
                </span>
                {tohStatus?.last_synced_at
                  ? ` • Last cloud diff: ${new Date(tohStatus.last_synced_at).toLocaleString()}`
                  : " • Built-in seed active (click Check for Updates to merge full OpenWrt ToH)"}
              </p>
            </div>
            <button
              type="button"
              onClick={handleSyncToh}
              disabled={syncingToh}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${syncingToh ? "animate-spin" : ""}`} />
              {syncingToh ? "Checking OpenWrt ToH..." : "Check & Update ToH Cache"}
            </button>
          </div>

          {syncMessage && (
            <div className="rounded-lg border border-indigo-500/30 bg-indigo-950/30 px-3 py-2 text-xs text-indigo-200">
              {syncMessage}
            </div>
          )}

          {/* Live Autocomplete Combobox */}
          <div className="relative">
            <label className="mb-1 block text-xs font-medium text-slate-300">
              Search OpenWrt Table of Hardware (Auto-Complete)
            </label>
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
              <input
                value={tohQuery}
                onFocus={() => setTohFocused(true)}
                onBlur={() => window.setTimeout(() => setTohFocused(false), 180)}
                onChange={(e) => {
                  setTohQuery(e.target.value);
                  setTohFocused(true);
                }}
                placeholder="Start typing router brand, model, chipset, or FCC ID (e.g. Cudy WR3000S, GL-MT3000, Archer C7)..."
                className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2 pl-9 pr-3 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>

            {tohFocused && tohResults.length > 0 && (
              <div className="absolute z-20 mt-1 max-h-60 w-full space-y-1 overflow-y-auto rounded-lg border border-indigo-500/40 bg-slate-950 p-1.5 shadow-2xl">
                {tohResults.map((dev, i) => (
                  <button
                    key={`${dev.brand}-${dev.model}-${dev.version}-${i}`}
                    type="button"
                    onMouseDown={(e) => {
                      e.preventDefault();
                      selectTohDevice(dev);
                    }}
                    className="flex w-full items-center justify-between rounded-md px-3 py-2 text-left text-xs hover:bg-indigo-600/20"
                  >
                    <div>
                      <span className="font-semibold text-slate-100">
                        {dev.brand} {dev.model} {dev.version}
                      </span>
                      <span className="ml-2 rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-indigo-300">
                        {dev.target}/{dev.subtarget}
                      </span>
                      {dev.profile_status === "verified" && dev.asu_profile && (
                        <span className="ml-1.5 rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                          {dev.asu_profile}
                        </span>
                      )}
                      {dev.profile_status === "ambiguous" && (
                        <span className="ml-1.5 rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] text-amber-300">
                          Choose layout
                        </span>
                      )}
                      {dev.profile_status === "unverified" && (
                        <span className="ml-1.5 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">
                          Unverified
                        </span>
                      )}
                    </div>
                    <div className="font-mono text-[11px] text-slate-400">
                      {dev.flash_mb ?? "?"}MB Flash / {dev.ram_mb ?? "?"}MB RAM
                    </div>
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="grid gap-3 md:grid-cols-3">
            <div className="md:col-span-2">
              <label className="mb-1 block text-xs font-medium text-slate-400">
                Quick-Pick Common Targets
              </label>
              <div className="flex flex-wrap gap-2">
                {QUICK_HARDWARE.map((hw) => (
                  <button
                    key={hw.profile}
                    type="button"
                    onClick={() => {
                      setSelectedHwMeta(null);
                      setProfileLookup(null);
                      setDraft((prev) => ({
                        ...prev,
                        target: hw.target,
                        profile: hw.profile,
                        profileStatus: "verified",
                        candidateProfiles: [],
                        profileDefaultPackages: [],
                        defaultsCompleteness: "unknown",
                        deviceLabel: hw.label,
                        deviceFlashMb: hw.flashMb,
                        hardwareWarnings: hw.warnings,
                      }));
                      setTohQuery(hw.label);
                    }}
                    className={`rounded-lg border px-3 py-1.5 text-xs transition ${
                      draft.profile === hw.profile
                        ? "border-indigo-500 bg-indigo-500/20 text-indigo-200"
                        : "border-slate-700 bg-slate-950 text-slate-300 hover:border-slate-600"
                    }`}
                  >
                    {hw.label}
                  </button>
                ))}
              </div>
            </div>
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <label className="block text-xs font-medium text-slate-400">
                  OpenWrt Release Branch
                </label>
                <button
                  type="button"
                  onClick={handleRefreshReleases}
                  disabled={refreshingReleases}
                  className="inline-flex items-center gap-1 text-[11px] text-indigo-300 hover:text-indigo-200 disabled:opacity-50"
                >
                  <RefreshCw className={`h-3 w-3 ${refreshingReleases ? "animate-spin" : ""}`} />
                  Refresh
                </button>
              </div>
              <select
                value={draft.openwrtBranch}
                onChange={(e) => {
                  const chosenBranch = releaseBranches.find((b) => b.branch === e.target.value);
                  setDraft((prev) => ({
                    ...prev,
                    openwrtBranch: e.target.value,
                    openwrtVersion: chosenBranch?.latest ?? prev.openwrtVersion,
                  }));
                }}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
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

              {/* Secondary Point-Release Dropdown */}
              {(() => {
                const activeBranch = releaseBranches.find((b) => b.branch === draft.openwrtBranch);
                const versions = activeBranch?.versions ?? [draft.openwrtVersion];
                return (
                  <div>
                    <label className="mb-1 block text-[11px] font-medium text-slate-400">
                      Exact Point Release ({draft.openwrtBranch})
                    </label>
                    <select
                      value={draft.openwrtVersion}
                      onChange={(e) =>
                        setDraft((prev) => ({ ...prev, openwrtVersion: e.target.value }))
                      }
                      className="w-full rounded-lg border border-indigo-500/40 bg-slate-950 px-3 py-1.5 font-mono text-xs text-indigo-200"
                    >
                      {versions.map((v, idx) => (
                        <option key={v} value={v}>
                          {v}
                          {idx === 0 && v !== "SNAPSHOT" ? " (Latest)" : ""}
                        </option>
                      ))}
                    </select>
                  </div>
                );
              })()}
            </div>
          </div>

          {/* Active Selection Inputs */}
          <div className="grid gap-3 md:grid-cols-3">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Target / Subtarget</label>
              <input
                value={draft.target}
                onChange={(e) => {
                  setSelectedHwMeta(null);
                  setDraft((prev) => ({
                    ...prev,
                    target: e.target.value,
                    profileStatus: "unverified",
                    profileDefaultPackages: [],
                    defaultsCompleteness: "unknown",
                  }));
                }}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">ASU Profile ID</label>
              <input
                value={draft.profile}
                onChange={(e) => {
                  setSelectedHwMeta(null);
                  setDraft((prev) => ({
                    ...prev,
                    profile: e.target.value,
                    profileStatus: "unverified",
                    profileDefaultPackages: [],
                    defaultsCompleteness: "unknown",
                  }));
                }}
                placeholder={
                  draft.profileStatus === "ambiguous"
                    ? "Select variant below..."
                    : "e.g. cudy_wr3000s-v1"
                }
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
              />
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

          {/* Ambiguous Layout / Variant Disambiguation */}
          {draft.candidateProfiles.length > 0 &&
            (draft.profileStatus === "ambiguous" ||
              draft.profileStatus === "unsupported_in_release") && (
              <div className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-950/25 p-3">
                <div className="text-xs font-semibold text-amber-200">
                  {draft.profileStatus === "ambiguous"
                    ? "Hardware Variant / Boot Layout Choice Required"
                    : "Candidate Profiles Found for This Hardware"}
                </div>
                <div className="flex flex-wrap gap-2">
                  {draft.candidateProfiles.map((cand) => (
                    <button
                      key={cand.id}
                      type="button"
                      onClick={() =>
                        setDraft((prev) => ({
                          ...prev,
                          profile: cand.id,
                          profileStatus: "unverified",
                          profileDefaultPackages: [],
                          defaultsCompleteness: "unknown",
                        }))
                      }
                      className={`rounded-lg border px-3 py-1.5 text-left text-xs transition ${
                        draft.profile === cand.id
                          ? "border-indigo-500 bg-indigo-500/20 text-indigo-100"
                          : "border-amber-500/30 bg-slate-950 text-amber-100 hover:border-amber-400"
                      }`}
                    >
                      <div className="font-mono font-semibold">{cand.id}</div>
                      {cand.label !== cand.id && (
                        <div className="text-[11px] text-slate-300">{cand.label}</div>
                      )}
                    </button>
                  ))}
                </div>
              </div>
            )}

          {/* Profile Validation Status Indicator */}
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs">
            <span className="text-slate-300">
              {validatingProfile
                ? `Checking ${draft.target} profile against OpenWrt ${draft.openwrtVersion}...`
                : profileLookup?.detail ||
                  (draft.profileStatus === "verified"
                    ? `Canonical profile '${draft.profile}' mapped for ${draft.target}.`
                    : draft.profileStatus === "ambiguous"
                      ? "Choose the exact installation layout above before building."
                      : "Selection has not been verified against online release metadata yet.")}
            </span>
            <span
              className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                draft.profileStatus === "verified"
                  ? "bg-emerald-500/20 text-emerald-300"
                  : draft.profileStatus === "unsupported_in_release"
                    ? "bg-rose-500/20 text-rose-300"
                    : draft.profileStatus === "ambiguous"
                      ? "bg-amber-500/20 text-amber-300"
                      : "bg-slate-800 text-slate-300"
              }`}
            >
              {draft.profileStatus === "verified"
                ? `Verified (${draft.openwrtVersion})`
                : draft.profileStatus === "unsupported_in_release"
                  ? `Unsupported in ${draft.openwrtVersion}`
                  : draft.profileStatus === "ambiguous"
                    ? "Layout choice needed"
                    : draft.profileStatus === "offline_unverified"
                      ? "Unverified (offline)"
                      : "Unverified"}
            </span>
          </div>

          {draft.hardwareWarnings.map((w) => (
            <div
              key={w}
              className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-950/30 p-3 text-xs text-amber-200"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
              <span>{w}</span>
            </div>
          ))}
        </div>
      )}

      {/* Step 3: Network & Wireless */}
      {step === 3 && (
        <div className="space-y-5 rounded-xl border border-slate-800 bg-slate-900/70 p-5">
          <div>
            <h2 className="text-lg font-semibold text-slate-100">
              Step 3: Network &amp; Wireless Configuration
            </h2>
            <p className="text-xs text-slate-400">
              Tailored for role: <span className="font-mono text-indigo-300">{draft.role}</span>
            </p>
          </div>

          <div className="grid gap-4 md:grid-cols-3">
            <div>
              <label className="mb-1 block text-xs text-slate-400">LAN Mode</label>
              <select
                value={draft.lanProto}
                onChange={(e) =>
                  setDraft((prev) => ({
                    ...prev,
                    lanProto: e.target.value as "static" | "dhcp",
                  }))
                }
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
              >
                <option value="static">Static IP</option>
                {!isRouter && <option value="dhcp">DHCP Client (Upstream Router)</option>}
              </select>
            </div>
            {draft.lanProto === "static" && (
              <>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">LAN IP Address</label>
                  <input
                    value={draft.lanIp}
                    onChange={(e) => setDraft((prev) => ({ ...prev, lanIp: e.target.value }))}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">
                    {isRouter ? "WAN Protocol" : "Upstream Gateway"}
                  </label>
                  {isRouter ? (
                    <select
                      value={draft.wanProto}
                      onChange={(e) =>
                        setDraft((prev) => ({
                          ...prev,
                          wanProto: e.target.value as "dhcp" | "pppoe" | "static",
                        }))
                      }
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
                    >
                      <option value="dhcp">DHCP</option>
                      <option value="pppoe">PPPoE</option>
                      <option value="static">Static</option>
                    </select>
                  ) : (
                    <input
                      value={draft.gateway}
                      onChange={(e) => setDraft((prev) => ({ ...prev, gateway: e.target.value }))}
                      placeholder="192.168.1.1"
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100"
                    />
                  )}
                </div>
              </>
            )}
          </div>

          <div className="grid gap-4 border-t border-slate-800 pt-4 md:grid-cols-3">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Wi-Fi SSID</label>
              <input
                value={draft.ssid}
                onChange={(e) => setDraft((prev) => ({ ...prev, ssid: e.target.value }))}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Security Mode</label>
              <select
                value={draft.wifiEncryption}
                onChange={(e) =>
                  setDraft((prev) => ({ ...prev, wifiEncryption: e.target.value }))
                }
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
              >
                {WIFI_SECURITY_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">
                {draft.wifiEncryption === "wep+open"
                  ? "WEP Key (5/13 ASCII or 10/26 Hex)"
                  : "Wi-Fi Passphrase"}
              </label>
              <SecretInput
                disabled={!selectedSecurity?.requiresKey}
                value={selectedSecurity?.requiresKey ? draft.wifiKey : ""}
                onChange={(val) => setDraft((prev) => ({ ...prev, wifiKey: val }))}
                placeholder={
                  selectedSecurity?.requiresKey
                    ? "Min 8 characters"
                    : "Disabled (Open Network)"
                }
                className="text-sm"
                ariaLabel="Reveal Wi-Fi passphrase"
              />
            </div>
          </div>

          {(selectedSecurity?.legacy || selectedSecurity?.insecure) && (
            <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-950/30 p-3 text-xs text-amber-200">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
              <span>
                {draft.wifiEncryption === "none"
                  ? "Open Wi-Fi transmits traffic unencrypted. Recommended only for isolated guest/captive networks."
                  : draft.wifiEncryption === "wep+open"
                    ? "WEP is a deprecated Legacy protocol for legacy devices only (e.g. Nintendo DS, retro hardware) and is easily cracked. Isolate on a separate VLAN."
                    : "WPA-PSK (Legacy) is intended only for legacy devices that cannot connect to WPA2/WPA3."}
              </span>
            </div>
          )}

          {isMesh && (
            <div className="grid gap-4 rounded-lg border border-amber-500/30 bg-amber-950/20 p-4 md:grid-cols-3">
              <div>
                <label className="mb-1 block text-xs text-amber-200">802.11s Mesh ID</label>
                <input
                  value={draft.meshId}
                  onChange={(e) => setDraft((prev) => ({ ...prev, meshId: e.target.value }))}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-amber-200">Mesh SAE Key</label>
                <SecretInput
                  value={draft.meshKey}
                  onChange={(val) => setDraft((prev) => ({ ...prev, meshKey: val }))}
                  placeholder="Encrypted mesh backhaul key (min 8)"
                  className="text-sm"
                  ariaLabel="Reveal mesh SAE key"
                />
              </div>
              <div className="flex items-end pb-2">
                <label className="flex items-center gap-2 text-xs text-amber-200">
                  <input
                    type="checkbox"
                    checked={draft.useBatmanAdv}
                    onChange={(e) =>
                      setDraft((prev) => ({ ...prev, useBatmanAdv: e.target.checked }))
                    }
                  />
                  Enable `batman-adv` L2 routing (`bat0`)
                </label>
              </div>
            </div>
          )}

          {/* Router Admin Login Credentials (Always Shown Regardless of Role) */}
          <div className="space-y-3 rounded-lg border border-slate-800 bg-slate-950/60 p-4">
            <div>
              <h3 className="text-xs font-semibold text-slate-200">
                Router Admin Login Credentials (LuCI &amp; SSH)
              </h3>
              <p className="text-[11px] text-slate-400">
                Applies to all roles. Sets the router&rsquo;s administrative login baked into first-boot setup.
              </p>
            </div>
            <div className="grid gap-4 md:grid-cols-2">
              <div>
                <label className="mb-1 block text-xs text-slate-400">Router Username</label>
                <input
                  value={draft.adminUsername}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, adminUsername: e.target.value }))
                  }
                  placeholder="root"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Router Password</label>
                <SecretInput
                  value={draft.adminPassword}
                  onChange={(val) => setDraft((prev) => ({ ...prev, adminPassword: val }))}
                  placeholder="Set strong admin password"
                  className="text-sm"
                  ariaLabel="Reveal router admin password"
                />
              </div>
            </div>
          </div>

          <div className="grid gap-4 md:grid-cols-3">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Country Code</label>
              <input
                value={draft.countryCode}
                maxLength={2}
                onChange={(e) =>
                  setDraft((prev) => ({ ...prev, countryCode: e.target.value.toUpperCase() }))
                }
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm uppercase text-slate-100"
              />
            </div>
            <div className="md:col-span-2">
              <label className="mb-1 block text-xs text-slate-400">
                Root SSH Authorized Key (Optional)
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
        </div>
      )}

      {/* Step 4: Fleet Adoption Binding */}
      {step === 4 && (
        <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/70 p-5">
          <div>
            <h2 className="text-lg font-semibold text-slate-100">
              Step 4: Fleet Adoption &amp; Controller Binding
            </h2>
            <p className="text-xs text-slate-400">
              Optionally bind this device to your OpenWrt Forge Controller so `forge-agent` checks into `/api/v1/agent/inform` on first boot.
            </p>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Device Hostname</label>
              <input
                value={draft.hostname}
                onChange={(e) => setDraft((prev) => ({ ...prev, hostname: e.target.value }))}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100"
              />
            </div>
            <div className="flex items-end">
              <label className="flex w-full cursor-pointer items-center gap-2.5 rounded-lg border border-slate-700 bg-slate-950/80 px-3 py-2 text-xs font-medium text-slate-200 hover:border-indigo-500/50">
                <input
                  type="checkbox"
                  checked={draft.adoptionEnabled}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, adoptionEnabled: e.target.checked }))
                  }
                />
                <span>Enable Fleet Adoption (Controller Binding &amp; QEMU Adoption Test)</span>
              </label>
            </div>
          </div>

          {!draft.adoptionEnabled && (
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 px-3.5 py-2.5 text-xs text-slate-400">
              Standalone mode: Fleet Adoption is not selected, so Check #6 (Loopback Adoption Test) will remain inactive during QEMU verification.
            </div>
          )}

          <div
            className={`space-y-4 transition-opacity ${
              draft.adoptionEnabled ? "opacity-100" : "pointer-events-none opacity-45"
            }`}
          >
            <div className="grid gap-4 md:grid-cols-2">
              <div>
                <label className="mb-1 block text-xs text-slate-400">Target Site</label>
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
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 disabled:cursor-not-allowed"
                >
                  <option value="">(Unbound / Manual Controller URL)</option>
                  {sites.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name} ({s.controller_url})
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <div className="mb-1 flex items-center justify-between">
                  <label className="block text-xs text-slate-400">Controller URL</label>
                  <button
                    type="button"
                    disabled={!draft.adoptionEnabled}
                    onClick={() =>
                      setDraft((prev) => ({
                        ...prev,
                        controllerUrl: "http://10.0.2.2:8000",
                      }))
                    }
                    className="font-mono text-[10px] text-indigo-300 hover:text-indigo-200 disabled:opacity-40"
                  >
                    Use Docker QEMU (10.0.2.2:8000)
                  </button>
                </div>
                <input
                  disabled={!draft.adoptionEnabled}
                  value={draft.controllerUrl}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, controllerUrl: e.target.value }))
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100 disabled:cursor-not-allowed"
                />
              </div>
              <div className="md:col-span-2">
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
                      : "Auto-loaded when you select a target site, or paste manually"
                  }
                  className="font-mono text-sm"
                  ariaLabel="Reveal site enrollment token"
                />
                {siteTokenError ? (
                  <p className="mt-1 text-[11px] text-amber-300">{siteTokenError}</p>
                ) : siteTokenNotice ? (
                  <p className="mt-1 text-[11px] text-emerald-300">{siteTokenNotice}</p>
                ) : (
                  <p className="mt-1 text-[11px] text-slate-400">
                    Tokens are stored encrypted at rest on the controller and automatically pulled when you pick a Target Site (older sites created before this update need one click on Rotate Token under Sites &amp; Adoption).
                  </p>
                )}
              </div>
            </div>

            <label className="flex items-center gap-2 text-xs text-slate-300">
              <input
                type="checkbox"
                disabled={!draft.adoptionEnabled}
                checked={draft.autoAdopt}
                onChange={(e) => setDraft((prev) => ({ ...prev, autoAdopt: e.target.checked }))}
              />
              Auto-adopt immediately when device checks in with valid enrollment token
            </label>
          </div>
        </div>
      )}

      {/* Step 5: Review, Pre-Flight & Live Progress Build */}
      {step === 5 && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-4">
            <div>
              <h2 className="text-base font-semibold text-slate-100">
                Step 5: Review, QEMU Pre-Flight &amp; Build
              </h2>
              <p className="text-xs text-slate-400">
                {draft.deviceLabel || draft.profile} •{" "}
                <span className="font-mono text-indigo-300">{draft.target}</span> • OpenWrt{" "}
                {draft.openwrtVersion} • Role: {draft.role}
              </p>
            </div>
            <button
              type="button"
              onClick={onSwitchToAdvanced}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
            >
              <Sliders className="h-3.5 w-3.5" />
              Customize in Advanced Mode
            </button>
          </div>

          {(() => {
            const effectiveDisabled = getEffectiveDisabledServices(
              draft.role,
              roles,
              draft.disabledServicesOverride
            );
            const hasCustomOverride = Boolean(
              draft.useCustomUciOverride && draft.customUciDefaults?.trim()
            );
            const isStaleOverride = Boolean(
              hasCustomOverride &&
                draft.customUciSnapshotKey !== null &&
                draft.customUciSnapshotKey !== computeSettingsFingerprint(draft)
            );
            return (
              <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-900/70 px-4 py-3 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 text-slate-300">
                    <span className="text-slate-400">First-boot script source:</span>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                        hasCustomOverride
                          ? "bg-amber-500/20 text-amber-200"
                          : "bg-emerald-500/20 text-emerald-300"
                      }`}
                    >
                      {hasCustomOverride
                        ? "Custom UCI Override"
                        : "Auto-generated from current settings"}
                    </span>
                  </div>
                  <div className="text-[11px] text-slate-400">
                    Disabled services:{" "}
                    <span className="font-mono text-slate-200">
                      {effectiveDisabled.length ? effectiveDisabled.join(", ") : "none"}
                    </span>
                  </div>
                </div>
                {isStaleOverride && (
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-950/40 px-3 py-2 text-amber-200">
                    <span>
                      Warning: Role, network, Wi-Fi, or credentials changed after your custom UCI override was created. Your custom script will override these edits unless reverted.
                    </span>
                    <button
                      type="button"
                      onClick={() =>
                        setDraft((prev) => ({
                          ...prev,
                          useCustomUciOverride: false,
                          customUciDefaults: null,
                          customUciSnapshotKey: null,
                        }))
                      }
                      className="rounded border border-amber-400/50 bg-amber-500/20 px-2.5 py-1 text-[11px] font-semibold text-amber-100 hover:bg-amber-500/30"
                    >
                      Revert to Auto-Generated
                    </button>
                  </div>
                )}
              </div>
            );
          })()}

          <ConflictDiffPanel resolution={resolution} loading={resolving} />

          {uciPreview && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-900/70 px-4 py-3 text-xs">
              <span className="text-slate-300">
                Generated `/etc/uci-defaults/99-forge-bootstrap`:{" "}
                <span className="font-mono text-emerald-300">
                  {(uciPreview.size_bytes / 1024).toFixed(1)} KB
                </span>{" "}
                / {(uciPreview.max_asu_bytes / 1024).toFixed(0)} KB ASU limit
              </span>
              <label className="flex items-center gap-2 text-slate-300">
                <input
                  type="checkbox"
                  checked={draft.runQemuPreflight}
                  onChange={(e) =>
                    setDraft((prev) => ({ ...prev, runQemuPreflight: e.target.checked }))
                  }
                />
                Run QEMU Boot Verification automatically after build (Tier 1)
              </label>
            </div>
          )}

          {buildError && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 p-3 text-xs text-rose-300">
              {buildError}
            </div>
          )}

          {activeBuild && (
            <BuildProgressCard build={activeBuild} onUpdated={onBuildUpdated} />
          )}

          <div className="flex justify-end">
            <button
              type="button"
              disabled={building || (resolution !== null && !resolution.can_build)}
              onClick={() => setShowBuildModal(true)}
              className="inline-flex items-center gap-2 rounded-xl bg-indigo-600 px-6 py-2.5 text-sm font-semibold text-white shadow-lg shadow-indigo-500/20 hover:bg-indigo-500 disabled:opacity-50"
            >
              <Rocket className="h-4 w-4" />
              {building ? "Starting Build..." : "Build Firmware Image"}
            </button>
          </div>

          <BuildOptionsModal
            open={showBuildModal}
            targetLabel={draft.deviceLabel || draft.profile}
            onConfirm={handleConfirmBuild}
            onCancel={() => setShowBuildModal(false)}
          />
        </div>
      )}

      {/* Footer Nav */}
      <div className="flex items-center justify-between border-t border-slate-800 pt-4">
        <button
          type="button"
          disabled={step === 1}
          onClick={() => setStep((s) => Math.max(1, s - 1))}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-4 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Back
        </button>
        {step < 5 && (
          <button
            type="button"
            onClick={handleNextStep}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-500"
          >
            Next Step
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        )}
      </div>
    </div>
  );
}
