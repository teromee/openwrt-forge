import {
  Activity,
  Cpu,
  Hammer,
  History,
  KeyRound,
  Layers,
  Network,
  RotateCcw,
  Server,
  Settings,
  Sliders,
  Wand2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import {
  getHealth,
  getOperatorApiKey,
  getRoles,
  getSiteEnrollmentToken,
  listBuilds,
  listDevices,
  listFleetEvents,
  listHilBenches,
  listSites,
  listTemplates,
  setOperatorApiKey,
} from "./api/client";
import { AdvancedBuilder } from "./components/AdvancedBuilder";
import { BuildHistory } from "./components/BuildHistory";
import { HilPanel } from "./components/HilPanel";
import { SettingsPanel } from "./components/SettingsPanel";
import { SimpleWizard } from "./components/SimpleWizard";
import { SitesPanel } from "./components/SitesPanel";
import { TopologyView } from "./components/TopologyView";
import {
  INITIAL_DRAFT,
  type AdoptionEventRecord,
  type BuilderDraftState,
  type BuildMode,
  type ConfigTemplate,
  type DeviceRecord,
  type FirmwareBuild,
  type HealthStatus,
  type HilBench,
  type RolePreset,
  type Site,
} from "./types/forge";
import { sanitizeDraftForStorage } from "./utils/draftState";

type NavTab = "builder" | "builds" | "hil" | "sites" | "topology" | "settings";

const STORAGE_KEY = "openwrt_forge_state_v1";

interface PersistedState {
  draft: BuilderDraftState;
  wizardStep: number;
  maxUnlockedStep: number;
  builderMode: BuildMode;
}

function loadPersisted(): PersistedState {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<PersistedState>;
      const savedDraft = parsed.draft;
      const rawDraft = { ...(savedDraft ?? {}) } as Record<string, unknown>;
      delete rawDraft.disabledServices;
      const migratedAdoptionEnabled =
        typeof savedDraft?.adoptionEnabled === "boolean"
          ? savedDraft.adoptionEnabled
          : Boolean(savedDraft?.siteId || savedDraft?.enrollmentToken);
      const hasExplicitCompleteness = typeof savedDraft?.defaultsCompleteness === "string";
      const sanitizedDraft = sanitizeDraftForStorage({
        ...INITIAL_DRAFT,
        ...(rawDraft as Partial<BuilderDraftState>),
        adoptionEnabled: migratedAdoptionEnabled,
        profileStatus: savedDraft?.profileStatus ?? INITIAL_DRAFT.profileStatus,
        candidateProfiles: Array.isArray(savedDraft?.candidateProfiles)
          ? savedDraft.candidateProfiles
          : [],
        profileDefaultPackages: hasExplicitCompleteness
          ? savedDraft?.profileDefaultPackages ?? []
          : [],
        defaultsCompleteness: hasExplicitCompleteness
          ? (savedDraft?.defaultsCompleteness as BuilderDraftState["defaultsCompleteness"])
          : "unknown",
        disabledServicesOverride: Array.isArray(savedDraft?.disabledServicesOverride)
          ? savedDraft.disabledServicesOverride
          : null,
      });
      return {
        draft: sanitizedDraft,
        wizardStep:
          typeof parsed.wizardStep === "number" && parsed.wizardStep >= 1 && parsed.wizardStep <= 5
            ? parsed.wizardStep
            : 1,
        maxUnlockedStep:
          typeof parsed.maxUnlockedStep === "number" &&
          parsed.maxUnlockedStep >= 1 &&
          parsed.maxUnlockedStep <= 5
            ? parsed.maxUnlockedStep
            : 1,
        builderMode: parsed.builderMode === "advanced" ? "advanced" : "simple",
      };
    }
  } catch {
    // ignore corrupted localStorage
  }
  return {
    draft: sanitizeDraftForStorage(INITIAL_DRAFT),
    wizardStep: 1,
    maxUnlockedStep: 1,
    builderMode: "simple",
  };
}

export function App() {
  const initial = loadPersisted();
  const [tab, setTab] = useState<NavTab>("builder");
  const [builderMode, setBuilderMode] = useState<BuildMode>(initial.builderMode);
  const [draft, setDraft] = useState<BuilderDraftState>(initial.draft);
  const [wizardStep, setWizardStep] = useState<number>(initial.wizardStep);
  const [maxUnlockedStep, setMaxUnlockedStep] = useState<number>(initial.maxUnlockedStep);

  const [apiKeyInput, setApiKeyInput] = useState<string>(() => getOperatorApiKey());
  const [authError, setAuthError] = useState<string | null>(null);

  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [roles, setRoles] = useState<RolePreset[]>([]);
  const [sites, setSites] = useState<Site[]>([]);
  const [devices, setDevices] = useState<DeviceRecord[]>([]);
  const [templates, setTemplates] = useState<ConfigTemplate[]>([]);
  const [events, setEvents] = useState<AdoptionEventRecord[]>([]);
  const [builds, setBuilds] = useState<FirmwareBuild[]>([]);
  const [hilBenches, setHilBenches] = useState<HilBench[]>([]);

  useEffect(() => {
    try {
      const toSave: PersistedState = {
        draft: sanitizeDraftForStorage(draft),
        wizardStep,
        maxUnlockedStep,
        builderMode,
      };
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(toSave));
    } catch {
      // ignore storage quota errors
    }
  }, [draft, wizardStep, maxUnlockedStep, builderMode]);

  const refreshData = useCallback(() => {
    setAuthError(null);
    const onAuthErr = (err: unknown) => {
      if (err instanceof Error && err.message.toLowerCase().includes("operator api key")) {
        setAuthError(err.message);
      }
    };
    getHealth().then(setHealth).catch(() => setHealth(null));
    getRoles().then(setRoles).catch(onAuthErr);
    listSites().then(setSites).catch(onAuthErr);
    listDevices().then(setDevices).catch(onAuthErr);
    listTemplates().then(setTemplates).catch(onAuthErr);
    listFleetEvents({ limit: 40 }).then(setEvents).catch(onAuthErr);
    listBuilds().then(setBuilds).catch(onAuthErr);
    listHilBenches().then(setHilBenches).catch(onAuthErr);
  }, []);

  useEffect(() => {
    refreshData();
  }, [refreshData]);

  useEffect(() => {
    if (tab !== "sites" && tab !== "topology") return;
    const timer = window.setInterval(() => {
      listDevices().then(setDevices).catch(() => {});
      listFleetEvents({ limit: 40 }).then(setEvents).catch(() => {});
    }, 5000);
    return () => window.clearInterval(timer);
  }, [tab]);

  function handleBuildCreated(created: FirmwareBuild) {
    setBuilds((prev) => [created, ...prev.filter((b) => b.id !== created.id)]);
  }

  function handleBuildUpdated(updated: FirmwareBuild) {
    setBuilds((prev) => prev.map((b) => (b.id === updated.id ? updated : b)));
  }

  function handleUseSiteInBuilder(site: Site, token?: string) {
    setDraft((prev) => ({
      ...prev,
      adoptionEnabled: true,
      siteId: site.id,
      controllerUrl: site.controller_url,
      countryCode: site.country_code,
      timezone: site.timezone,
      autoAdopt: site.auto_adopt,
      enrollmentToken: token ?? "",
    }));
    setTab("builder");
    if (!token) {
      getSiteEnrollmentToken(site.id)
        .then((res) => {
          setDraft((prev) =>
            prev.siteId === site.id ? { ...prev, enrollmentToken: res.enrollment_token } : prev
          );
        })
        .catch(() => {
          // Step 4 / AdvancedBuilder will display an actionable message if this is a legacy site
        });
    }
  }

  function handleResetWizard() {
    setDraft(INITIAL_DRAFT);
    setWizardStep(1);
    setMaxUnlockedStep(1);
    setBuilderMode("simple");
  }

  function handleSaveOperatorKey() {
    setOperatorApiKey(apiKeyInput);
    setApiKeyInput(getOperatorApiKey());
    refreshData();
  }

  function handleClearOperatorKey() {
    setOperatorApiKey("");
    setApiKeyInput("");
    refreshData();
  }

  return (
    <div className="flex min-h-screen bg-slate-950 text-slate-100">
      {/* Sidebar */}
      <aside className="hidden w-64 shrink-0 flex-col border-r border-slate-800/80 bg-slate-950 p-4 md:flex">
        <div className="flex items-center gap-2.5 px-2 py-2">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-indigo-600 text-white shadow-lg shadow-indigo-600/30">
            <Layers className="h-5 w-5" />
          </div>
          <div>
            <div className="text-sm font-bold tracking-tight text-slate-100">
              OpenWrt Forge
            </div>
            <div className="text-[11px] text-slate-400">Builder &amp; Fleet Controller</div>
          </div>
        </div>

        <nav className="mt-6 space-y-1">
          <button
            type="button"
            onClick={() => setTab("builder")}
            className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-sm font-medium transition ${
              tab === "builder"
                ? "bg-indigo-600/20 text-indigo-300"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <span className="flex items-center gap-2.5">
              <Hammer className="h-4 w-4" />
              Firmware Builder
            </span>
            {builderMode === "simple" && (
              <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                {wizardStep}/5
              </span>
            )}
          </button>
          <button
            type="button"
            onClick={() => {
              setTab("builds");
              listBuilds().then(setBuilds).catch(() => {});
            }}
            className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-sm font-medium transition ${
              tab === "builds"
                ? "bg-indigo-600/20 text-indigo-300"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <span className="flex items-center gap-2.5">
              <History className="h-4 w-4" />
              Build History
            </span>
            <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
              {builds.length}
            </span>
          </button>
          <button
            type="button"
            onClick={() => {
              setTab("hil");
              listHilBenches().then(setHilBenches).catch(() => {});
              listBuilds().then(setBuilds).catch(() => {});
            }}
            className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-sm font-medium transition ${
              tab === "hil"
                ? "bg-indigo-600/20 text-indigo-300"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <span className="flex items-center gap-2.5">
              <Cpu className="h-4 w-4" />
              HIL Bench
            </span>
            <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
              {hilBenches.length}
            </span>
          </button>
          <button
            type="button"
            onClick={() => {
              setTab("sites");
              listSites().then(setSites).catch(() => {});
              listDevices().then(setDevices).catch(() => {});
              listTemplates().then(setTemplates).catch(() => {});
              listFleetEvents({ limit: 40 }).then(setEvents).catch(() => {});
            }}
            className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-sm font-medium transition ${
              tab === "sites"
                ? "bg-indigo-600/20 text-indigo-300"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <span className="flex items-center gap-2.5">
              <Server className="h-4 w-4" />
              Sites &amp; Adoption
            </span>
            <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
              {sites.length}
            </span>
          </button>
          <button
            type="button"
            onClick={() => {
              setTab("topology");
              listTemplates().then(setTemplates).catch(() => {});
            }}
            className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-sm font-medium transition ${
              tab === "topology"
                ? "bg-indigo-600/20 text-indigo-300"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <span className="flex items-center gap-2.5">
              <Network className="h-4 w-4" />
              Topology &amp; MCP
            </span>
            <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
              {devices.length}
            </span>
          </button>
          <button
            type="button"
            onClick={() => setTab("settings")}
            className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-sm font-medium transition ${
              tab === "settings"
                ? "bg-indigo-600/20 text-indigo-300"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <span className="flex items-center gap-2.5">
              <Settings className="h-4 w-4" />
              Settings
            </span>
            {health?.source_priority && health.source_priority !== "remote_first" && (
              <span
                className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                  health.source_priority === "local_only"
                    ? "bg-amber-500/20 text-amber-300"
                    : "bg-indigo-500/20 text-indigo-300"
                }`}
              >
                {health.source_priority === "local_only" ? "Offline" : "Local"}
              </span>
            )}
          </button>
        </nav>

        <div className="mt-auto space-y-3">
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 text-xs">
            <div className="flex items-center gap-1.5 font-semibold text-slate-200">
              <KeyRound className="h-3.5 w-3.5 text-indigo-400" />
              Operator Auth (Session)
            </div>
            <p className="mt-1 text-[10px] leading-relaxed text-slate-400">
              Stored in <span className="font-mono">sessionStorage</span> only (cleared when tab closes).
            </p>
            <input
              type="password"
              value={apiKeyInput}
              onChange={(e) => setApiKeyInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") handleSaveOperatorKey();
              }}
              placeholder="Operator API Key..."
              aria-label="Operator API Key"
              className="mt-2 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
            />
            <div className="mt-2 flex gap-1.5">
              <button
                type="button"
                onClick={handleSaveOperatorKey}
                className="flex-1 rounded-md bg-indigo-600/80 px-2 py-1 text-[11px] font-medium text-white hover:bg-indigo-600"
              >
                Save / Apply
              </button>
              <button
                type="button"
                onClick={handleClearOperatorKey}
                className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
              >
                Clear
              </button>
            </div>
          </div>

          <button
            type="button"
            onClick={handleResetWizard}
            className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-2 text-xs text-slate-400 hover:border-slate-700 hover:text-slate-200"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            Reset Builder Draft
          </button>
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 text-[11px] text-slate-400">
            <div className="font-semibold text-slate-300">Roadmap Status</div>
            <ul className="mt-1.5 space-y-1">
              <li className="text-emerald-300">✓ Phase 1–3A: Builder &amp; QEMU</li>
              <li className="text-emerald-300">✓ Phase 3B: UART/TFTP HIL (SoC-Agnostic)</li>
              <li className="text-emerald-300">✓ Phase 4: Fleet, Topology &amp; MCP</li>
              <li>• Phase 5: Local ImageBuilder &amp; UI</li>
            </ul>
          </div>
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex flex-1 flex-col">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 bg-slate-950/80 px-6 py-3.5 backdrop-blur">
          <div className="flex items-center gap-3">
            <h1 className="text-base font-semibold text-slate-100">
              {tab === "builder"
                ? "OpenWrt Firmware Builder"
                : tab === "builds"
                  ? "Build History & Artifacts"
                  : tab === "hil"
                    ? "Hardware-in-the-Loop (UART / TFTP Bench)"
                    : tab === "topology"
                      ? "Fleet Topology & FastMCP Server"
                      : tab === "settings"
                        ? "Application Settings & Offline Mirrors"
                        : "Sites & Fleet Adoption Controller"}
            </h1>

            {tab === "builder" && (
              <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-0.5 text-xs">
                <button
                  type="button"
                  onClick={() => setBuilderMode("simple")}
                  className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1 font-medium transition ${
                    builderMode === "simple"
                      ? "bg-indigo-600 text-white"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  <Wand2 className="h-3.5 w-3.5" />
                  Simple 5-Step
                </button>
                <button
                  type="button"
                  onClick={() => setBuilderMode("advanced")}
                  className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1 font-medium transition ${
                    builderMode === "advanced"
                      ? "bg-indigo-600 text-white"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  <Sliders className="h-3.5 w-3.5" />
                  Advanced
                </button>
              </div>
            )}
          </div>

          <div className="flex items-center gap-2 text-xs">
            {health?.source_priority && health.source_priority !== "remote_first" && (
              <button
                type="button"
                onClick={() => setTab("settings")}
                title="Open Application Settings"
                className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 font-medium transition ${
                  health.source_priority === "local_only"
                    ? "bg-amber-500/15 text-amber-300 hover:bg-amber-500/25"
                    : "bg-indigo-500/15 text-indigo-300 hover:bg-indigo-500/25"
                }`}
              >
                <Settings className="h-3.5 w-3.5" />
                {health.source_priority === "local_only" ? "Local-Only Mode" : "Local-First Mode"}
              </button>
            )}
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 font-medium ${
                health?.status === "ok"
                  ? "bg-emerald-500/15 text-emerald-300"
                  : "bg-rose-500/15 text-rose-300"
              }`}
            >
              <Activity className="h-3.5 w-3.5" />
              {health?.status === "ok"
                ? `API Online • ${health.toh_cached_devices} ToH devices`
                : "API Offline"}
            </span>
          </div>
        </header>

        <main className="mx-auto w-full max-w-7xl flex-1 p-6">
          {authError && (
            <div className="mb-4 flex items-center justify-between gap-3 rounded-xl border border-amber-500/40 bg-amber-950/40 px-4 py-3 text-xs text-amber-200">
              <span>{authError}</span>
              <button
                type="button"
                onClick={() => setAuthError(null)}
                aria-label="Dismiss auth notice"
                className="rounded p-1 text-amber-300 hover:bg-amber-900/50"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          )}
          {tab === "builder" && builderMode === "simple" && (
            <SimpleWizard
              draft={draft}
              setDraft={setDraft}
              roles={roles}
              sites={sites}
              step={wizardStep}
              setStep={setWizardStep}
              maxUnlockedStep={maxUnlockedStep}
              setMaxUnlockedStep={setMaxUnlockedStep}
              onSwitchToAdvanced={() => setBuilderMode("advanced")}
              onBuildCreated={handleBuildCreated}
              onBuildUpdated={handleBuildUpdated}
            />
          )}
          {tab === "builder" && builderMode === "advanced" && (
            <AdvancedBuilder
              draft={draft}
              setDraft={setDraft}
              roles={roles}
              sites={sites}
              onBuildCreated={handleBuildCreated}
              onBuildUpdated={handleBuildUpdated}
            />
          )}
          {tab === "builds" && (
            <BuildHistory
              builds={builds}
              onRefresh={() => listBuilds().then(setBuilds).catch(() => {})}
            />
          )}
          {tab === "hil" && <HilPanel builds={builds} onChanged={refreshData} />}
          {tab === "sites" && (
            <SitesPanel
              sites={sites}
              devices={devices}
              templates={templates}
              events={events}
              onRefresh={refreshData}
              onUseInBuilder={handleUseSiteInBuilder}
            />
          )}
          {tab === "topology" && (
            <TopologyView templates={templates} onFleetChanged={refreshData} />
          )}
          {tab === "settings" && <SettingsPanel onSettingsChanged={refreshData} />}
        </main>
      </div>
    </div>
  );
}
export default App;
