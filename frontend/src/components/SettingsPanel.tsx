import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  CheckCircle2,
  Database,
  FolderOpen,
  Globe,
  HardDrive,
  Loader2,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  ShieldAlert,
  Trash2,
  Upload,
  WifiOff,
  XCircle,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  getAppSettings,
  importLocalTohDb,
  resetAppSettings,
  snapshotLocalTohDb,
  testAppSources,
  updateAppSettings,
} from "../api/client";
import type {
  AppSettings,
  AppSettingsUpdate,
  SourcePriority,
  SourceProbeItem,
  SourceProbeResponse,
} from "../types/forge";

interface SettingsPanelProps {
  onSettingsChanged?: () => void;
}

const PRIORITY_OPTIONS: {
  id: SourcePriority;
  title: string;
  subtitle: string;
  badge: string;
}[] = [
  {
    id: "remote_first",
    title: "Remote -> Mirrors -> Local",
    subtitle:
      "Try primary OpenWrt/mirror URLs in order first; automatically fall back to local container mirror & local ToH DB if upstream is unreachable.",
    badge: "Default",
  },
  {
    id: "local_first",
    title: "Local -> Mirrors -> Remote",
    subtitle:
      "Prefer /data/local-mirror and local toh.json first inside Docker; fail over to configured mirrors or remote OpenWrt only when absent locally.",
    badge: "Mirror-First",
  },
  {
    id: "local_only",
    title: "Local Only (Air-Gapped)",
    subtitle:
      "Never contact public *.openwrt.org servers. Serves strictly from container local mirror, local ToH DB, and private LAN/Docker URLs.",
    badge: "Offline Safe",
  },
];

function isPublicOpenwrtUrl(url: string): boolean {
  try {
    const host = new URL(url).hostname.toLowerCase();
    return host === "openwrt.org" || host.endsWith(".openwrt.org");
  } catch {
    return url.toLowerCase().includes("openwrt.org");
  }
}

function formatBytes(bytes: number | null): string {
  if (bytes === null || bytes < 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

interface UrlListEditorProps {
  title: string;
  description: string;
  urls: string[];
  minItems?: number;
  placeholder: string;
  priority: SourcePriority;
  onChange: (next: string[]) => void;
}

function UrlListEditor({
  title,
  description,
  urls,
  minItems = 0,
  placeholder,
  priority,
  onChange,
}: UrlListEditorProps) {
  const [draftUrl, setDraftUrl] = useState("");
  const [inputErr, setInputErr] = useState<string | null>(null);

  function handleAdd() {
    const trimmed = draftUrl.trim().replace(/\/+$/, "");
    if (!trimmed) return;
    if (!/^https?:\/\/\S+$/i.test(trimmed)) {
      setInputErr("Enter a valid http:// or https:// URL without spaces.");
      return;
    }
    if (urls.includes(trimmed)) {
      setInputErr("This URL is already in the list.");
      return;
    }
    setInputErr(null);
    onChange([...urls, trimmed]);
    setDraftUrl("");
  }

  function move(idx: number, delta: -1 | 1) {
    const target = idx + delta;
    if (target < 0 || target >= urls.length) return;
    const copy = [...urls];
    const [item] = copy.splice(idx, 1);
    copy.splice(target, 0, item);
    onChange(copy);
  }

  function remove(idx: number) {
    if (urls.length <= minItems) return;
    onChange(urls.filter((_, i) => i !== idx));
  }

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-slate-100">{title}</h3>
          <p className="mt-0.5 text-xs text-slate-400">{description}</p>
        </div>
        <span className="shrink-0 rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] text-slate-300">
          {urls.length} source{urls.length === 1 ? "" : "s"}
        </span>
      </div>

      <div className="mt-3 space-y-2">
        {urls.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-700/80 bg-slate-950/50 px-3 py-2.5 text-xs text-slate-400">
            No remote URLs configured — container will rely on local mirror directory / cache.
          </div>
        ) : (
          urls.map((url, idx) => {
            const blocked = priority === "local_only" && isPublicOpenwrtUrl(url);
            return (
              <div
                key={url}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs"
              >
                <div className="flex min-w-0 flex-1 items-center gap-2">
                  <span
                    className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
                      idx === 0
                        ? "bg-indigo-500/20 text-indigo-300"
                        : "bg-slate-800 text-slate-400"
                    }`}
                  >
                    #{idx + 1}
                    {idx === 0 ? " Primary" : ""}
                  </span>
                  <span className="truncate font-mono text-slate-200" title={url}>
                    {url}
                  </span>
                  {blocked && (
                    <span className="inline-flex items-center gap-1 rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-300">
                      <WifiOff className="h-3 w-3" />
                      Blocked in Local-Only
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => move(idx, -1)}
                    disabled={idx === 0}
                    aria-label={`Move ${url} up`}
                    title="Move up (higher priority)"
                    className="rounded border border-slate-700 bg-slate-900 p-1 text-slate-300 hover:bg-slate-800 disabled:opacity-40"
                  >
                    <ArrowUp className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => move(idx, 1)}
                    disabled={idx === urls.length - 1}
                    aria-label={`Move ${url} down`}
                    title="Move down (lower priority)"
                    className="rounded border border-slate-700 bg-slate-900 p-1 text-slate-300 hover:bg-slate-800 disabled:opacity-40"
                  >
                    <ArrowDown className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => remove(idx)}
                    disabled={urls.length <= minItems}
                    aria-label={`Remove ${url}`}
                    title={
                      urls.length <= minItems
                        ? `At least ${minItems} URL required`
                        : "Remove URL"
                    }
                    className="rounded border border-slate-700 bg-slate-900 p-1 text-rose-300 hover:bg-rose-950/60 disabled:opacity-30"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            );
          })
        )}
      </div>

      <div className="mt-3 flex gap-2">
        <input
          type="text"
          value={draftUrl}
          onChange={(e) => {
            setDraftUrl(e.target.value);
            if (inputErr) setInputErr(null);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              handleAdd();
            }
          }}
          placeholder={placeholder}
          aria-label={`Add URL for ${title}`}
          className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
        />
        <button
          type="button"
          onClick={handleAdd}
          className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-600/20 px-3 py-1.5 text-xs font-medium text-indigo-200 hover:bg-indigo-600/35"
        >
          <Plus className="h-3.5 w-3.5" />
          Add URL
        </button>
      </div>
      {inputErr && <p className="mt-1.5 text-[11px] text-rose-300">{inputErr}</p>}
    </div>
  );
}

export function SettingsPanel({ onSettingsChanged }: SettingsPanelProps) {
  const [serverState, setServerState] = useState<AppSettings | null>(null);
  const [formPriority, setFormPriority] = useState<SourcePriority>("remote_first");
  const [asuUrls, setAsuUrls] = useState<string[]>([]);
  const [packageUrls, setPackageUrls] = useState<string[]>([]);
  const [tohUrls, setTohUrls] = useState<string[]>([]);
  const [localMirrorDir, setLocalMirrorDir] = useState("./data/local-mirror");
  const [localTohDbPath, setLocalTohDbPath] = useState("./data/local-mirror/toh.json");
  const [cacheTtl, setCacheTtl] = useState(86400);
  const [httpTimeout, setHttpTimeout] = useState(20);

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [dbActionBusy, setDbActionBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [noticeMsg, setNoticeMsg] = useState<string | null>(null);
  const [probeResult, setProbeResult] = useState<SourceProbeResponse | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const syncForm = useCallback((cfg: AppSettings) => {
    setServerState(cfg);
    setFormPriority(cfg.source_priority);
    setAsuUrls(cfg.asu_urls);
    setPackageUrls(cfg.package_download_urls);
    setTohUrls(cfg.toh_urls);
    setLocalMirrorDir(cfg.local_mirror_dir);
    setLocalTohDbPath(cfg.local_toh_db_path);
    setCacheTtl(cfg.cache_ttl_seconds);
    setHttpTimeout(cfg.http_timeout_seconds);
  }, []);

  const loadSettings = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const cfg = await getAppSettings();
      syncForm(cfg);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load application settings.");
    } finally {
      setLoading(false);
    }
  }, [syncForm]);

  useEffect(() => {
    loadSettings();
  }, [loadSettings]);

  const isDirty =
    serverState !== null &&
    (formPriority !== serverState.source_priority ||
      JSON.stringify(asuUrls) !== JSON.stringify(serverState.asu_urls) ||
      JSON.stringify(packageUrls) !== JSON.stringify(serverState.package_download_urls) ||
      JSON.stringify(tohUrls) !== JSON.stringify(serverState.toh_urls) ||
      localMirrorDir !== serverState.local_mirror_dir ||
      localTohDbPath !== serverState.local_toh_db_path ||
      Number(cacheTtl) !== serverState.cache_ttl_seconds ||
      Number(httpTimeout) !== serverState.http_timeout_seconds);

  function buildPayload(): AppSettingsUpdate {
    return {
      source_priority: formPriority,
      asu_urls: asuUrls,
      package_download_urls: packageUrls,
      toh_urls: tohUrls,
      local_mirror_dir: localMirrorDir.trim(),
      local_toh_db_path: localTohDbPath.trim(),
      cache_ttl_seconds: Math.max(60, Math.min(31536000, Number(cacheTtl) || 86400)),
      http_timeout_seconds: Math.max(2, Math.min(120, Number(httpTimeout) || 20)),
    };
  }

  async function handleSave() {
    setSaving(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const saved = await updateAppSettings(buildPayload());
      syncForm(saved);
      setNoticeMsg(
        `Settings saved (${PRIORITY_OPTIONS.find((p) => p.id === saved.source_priority)?.title ?? saved.source_priority}). Live API requests use the updated order immediately.`
      );
      onSettingsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to save settings.");
    } finally {
      setSaving(false);
    }
  }

  async function handleReset() {
    setSaving(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const resetCfg = await resetAppSettings();
      syncForm(resetCfg);
      setProbeResult(null);
      setNoticeMsg("Restored default OpenWrt Forge source & container mirror settings.");
      onSettingsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to reset settings.");
    } finally {
      setSaving(false);
    }
  }

  async function handleTestSources() {
    setTesting(true);
    setErrorMsg(null);
    try {
      const res = await testAppSources(buildPayload());
      setProbeResult(res);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to probe sources.");
    } finally {
      setTesting(false);
    }
  }

  async function ensurePathsSavedIfDirty(): Promise<void> {
    if (
      serverState &&
      (localTohDbPath.trim() !== serverState.local_toh_db_path ||
        localMirrorDir.trim() !== serverState.local_mirror_dir)
    ) {
      const saved = await updateAppSettings({
        local_mirror_dir: localMirrorDir.trim(),
        local_toh_db_path: localTohDbPath.trim(),
      });
      syncForm(saved);
    }
  }

  async function handleSnapshotTohDb() {
    setDbActionBusy(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      await ensurePathsSavedIfDirty();
      const updated = await snapshotLocalTohDb();
      syncForm(updated);
      setNoticeMsg(
        `Saved snapshot of ${updated.status.local_toh_db_device_count ?? updated.status.cached_toh_devices} ToH devices to ${updated.status.local_toh_db_path}.`
      );
      onSettingsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to export ToH snapshot.");
    } finally {
      setDbActionBusy(false);
    }
  }

  async function handleLoadLocalTohDb() {
    setDbActionBusy(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      await ensurePathsSavedIfDirty();
      const updated = await importLocalTohDb();
      syncForm(updated);
      setNoticeMsg(
        `Loaded ${updated.status.cached_toh_devices} OpenWrt devices from local DB (${updated.status.local_toh_db_path}) into active cache.`
      );
      onSettingsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load local ToH DB into cache.");
    } finally {
      setDbActionBusy(false);
    }
  }

  async function handleUploadTohFile(file: File | undefined) {
    if (!file) return;
    setDbActionBusy(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as unknown;
      await ensurePathsSavedIfDirty();
      const updated = await importLocalTohDb(parsed);
      syncForm(updated);
      setNoticeMsg(
        `Imported "${file.name}" (${updated.status.local_toh_db_device_count ?? 0} devices saved to local ToH DB & active cache).`
      );
      onSettingsChanged?.();
    } catch (err) {
      setErrorMsg(
        err instanceof Error
          ? `ToH JSON import failed: ${err.message}`
          : "ToH JSON import failed."
      );
    } finally {
      if (fileInputRef.current) fileInputRef.current.value = "";
      setDbActionBusy(false);
    }
  }

  if (loading && !serverState) {
    return (
      <div className="flex items-center justify-center rounded-2xl border border-slate-800 bg-slate-900/50 p-12 text-sm text-slate-400">
        <Loader2 className="mr-2 h-4 w-4 animate-spin text-indigo-400" />
        Loading application settings...
      </div>
    );
  }

  const statusInfo = serverState?.status;

  return (
    <div className="space-y-6">
      {/* Top Action Header */}
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-800 bg-slate-900/60 p-5">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-lg font-semibold text-slate-100">
              Application Settings &amp; Offline Mirrors
            </h2>
            <span
              className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                serverState?.using_defaults
                  ? "bg-slate-800 text-slate-300"
                  : "bg-indigo-500/20 text-indigo-300"
              }`}
            >
              {serverState?.using_defaults ? "Using Defaults" : "Custom Config Active"}
            </span>
            {isDirty && (
              <span className="rounded-full bg-amber-500/20 px-2.5 py-0.5 text-[11px] font-medium text-amber-300">
                Unsaved changes
              </span>
            )}
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Configure multi-mirror failover for ASU builders, package indices, and ToH metadata, plus Docker container local mirror and local OpenWrt DB fallbacks.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={handleTestSources}
            disabled={testing || saving}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
          >
            {testing ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="h-3.5 w-3.5" />
            )}
            Test All Sources
          </button>
          <button
            type="button"
            onClick={handleReset}
            disabled={saving || testing}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-300 hover:bg-slate-800 disabled:opacity-50"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            Reset to Defaults
          </button>
          <button
            type="button"
            onClick={handleSave}
            disabled={saving}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white shadow-sm hover:bg-indigo-500 disabled:opacity-50"
          >
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
            Save Settings
          </button>
        </div>
      </div>

      {errorMsg && (
        <div className="flex items-start gap-2.5 rounded-xl border border-rose-500/40 bg-rose-950/40 px-4 py-3 text-xs text-rose-200">
          <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
          <span>{errorMsg}</span>
        </div>
      )}

      {noticeMsg && (
        <div className="flex items-start gap-2.5 rounded-xl border border-emerald-500/40 bg-emerald-950/35 px-4 py-3 text-xs text-emerald-200">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
          <span>{noticeMsg}</span>
        </div>
      )}

      {/* Source Priority Cards */}
      <section className="rounded-2xl border border-slate-800 bg-slate-900/40 p-5">
        <div className="flex items-center gap-2">
          <Globe className="h-4 w-4 text-indigo-400" />
          <h3 className="text-sm font-semibold text-slate-100">Failover &amp; Offline Source Priority</h3>
        </div>
        <div className="mt-3 grid gap-3 md:grid-cols-3">
          {PRIORITY_OPTIONS.map((opt) => {
            const active = formPriority === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                onClick={() => setFormPriority(opt.id)}
                className={`flex flex-col rounded-xl border p-3.5 text-left transition ${
                  active
                    ? opt.id === "local_only"
                      ? "border-amber-500/70 bg-amber-950/30"
                      : "border-indigo-500 bg-indigo-600/15"
                    : "border-slate-800 bg-slate-950/60 hover:border-slate-700"
                }`}
              >
                <div className="flex w-full items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-slate-100">{opt.title}</span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                      active
                        ? opt.id === "local_only"
                          ? "bg-amber-500/20 text-amber-300"
                          : "bg-indigo-500/25 text-indigo-200"
                        : "bg-slate-800 text-slate-400"
                    }`}
                  >
                    {opt.badge}
                  </span>
                </div>
                <p className="mt-1.5 text-[11px] leading-relaxed text-slate-400">{opt.subtitle}</p>
              </button>
            );
          })}
        </div>

        {formPriority === "local_only" && (
          <div className="mt-3 flex items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-950/30 px-3 py-2 text-xs text-amber-200">
            <ShieldAlert className="h-4 w-4 shrink-0 text-amber-400" />
            <span>
              Air-gapped mode enabled: requests to <span className="font-mono">*.openwrt.org</span> are blocked. Ensure your local container mirror directory, local ToH DB, or LAN/Docker ASU URL is populated.
            </span>
          </div>
        )}
      </section>

      {/* Probe Results if tested */}
      {probeResult && (
        <section className="rounded-2xl border border-slate-800 bg-slate-900/50 p-5">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-slate-100">
              Source Health Probe Results ({probeResult.source_priority})
            </h3>
            <button
              type="button"
              onClick={() => setProbeResult(null)}
              className="text-xs text-slate-400 hover:text-slate-200"
            >
              Dismiss
            </button>
          </div>
          <div className="mt-3 space-y-2">
            {probeResult.results.map((item: SourceProbeItem, i: number) => (
              <div
                key={`${item.category}-${item.target}-${i}`}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs"
              >
                <div className="flex min-w-0 items-center gap-2.5">
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                    {item.category}
                  </span>
                  <span className="truncate font-mono text-slate-200">{item.target}</span>
                </div>
                <div className="flex items-center gap-2">
                  <span className="text-[11px] text-slate-400">{item.detail}</span>
                  {item.latency_ms !== null && (
                    <span className="font-mono text-[10px] text-slate-500">{item.latency_ms}ms</span>
                  )}
                  {item.skipped_by_mode ? (
                    <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-300">
                      <AlertTriangle className="h-3 w-3" />
                      Skipped
                    </span>
                  ) : item.ok ? (
                    <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium text-emerald-300">
                      <CheckCircle2 className="h-3 w-3" />
                      OK
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 rounded-full bg-rose-500/15 px-2 py-0.5 text-[10px] font-medium text-rose-300">
                      <XCircle className="h-3 w-3" />
                      Unavailable
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Remote & LAN Mirror Lists */}
      <div className="grid gap-4 lg:grid-cols-1">
        <UrlListEditor
          title="ASU Image & Metadata URLs"
          description="Ordered Attended Sysupgrade endpoints (e.g. primary OpenWrt ASU, self-hosted LAN ASU, or Docker container http://asu-local:8000)."
          urls={asuUrls}
          minItems={1}
          placeholder="http://asu-local:8000"
          priority={formPriority}
          onChange={setAsuUrls}
        />

        <UrlListEditor
          title="Package & Firmware Download Mirrors"
          description="Ordered package feed mirrors serving Packages(.gz), APKINDEX(.tar.gz), and profiles.json (e.g. http://mirror-local:8080)."
          urls={packageUrls}
          minItems={0}
          placeholder="http://mirror-local:8080"
          priority={formPriority}
          onChange={setPackageUrls}
        />

        <UrlListEditor
          title="Table of Hardware (toh.json) URLs"
          description="Ordered OpenWrt hardware catalog URLs used when syncing device metadata before falling back to local DB."
          urls={tohUrls}
          minItems={0}
          placeholder="http://mirror-local:8080/toh.json"
          priority={formPriority}
          onChange={setTohUrls}
        />
      </div>

      {/* Local Container Mirror Directory + Local OpenWrt DB */}
      <div className="grid gap-4 lg:grid-cols-2">
        {/* Local Container Mirror */}
        <section className="rounded-2xl border border-slate-800 bg-slate-900/40 p-5">
          <div className="flex items-center gap-2">
            <HardDrive className="h-4 w-4 text-indigo-400" />
            <h3 className="text-sm font-semibold text-slate-100">
              Docker Container Local Mirror Directory
            </h3>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Directory inside the API container (e.g. mounted from host via Docker volume) scanned for local <span className="font-mono">overview.json</span>, <span className="font-mono">profiles.json</span>, and OPKG/APK package indices.
          </p>

          <label className="mt-3 block text-xs font-medium text-slate-300">
            Mirror Path Inside Container
            <input
              type="text"
              value={localMirrorDir}
              onChange={(e) => setLocalMirrorDir(e.target.value)}
              className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
            />
          </label>

          {statusInfo && (
            <div className="mt-3 grid grid-cols-2 gap-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-slate-400">Directory:</span>
                <span
                  className={
                    statusInfo.local_mirror_exists ? "text-emerald-300" : "text-slate-400"
                  }
                >
                  {statusInfo.local_mirror_exists ? "Present" : "Not created"}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-slate-400">overview.json:</span>
                <span className={statusInfo.has_local_overview ? "text-emerald-300" : "text-slate-400"}>
                  {statusInfo.has_local_overview ? "Yes" : "No"}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-slate-400">Local profiles:</span>
                <span className="font-mono text-slate-200">{statusInfo.local_profile_files}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-slate-400">Local pkg indices:</span>
                <span className="font-mono text-slate-200">
                  {statusInfo.local_package_index_files}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-slate-400">Cached profiles:</span>
                <span className="font-mono text-slate-300">{statusInfo.cached_asu_profiles}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-slate-400">Cached pkg idx:</span>
                <span className="font-mono text-slate-300">{statusInfo.cached_package_indices}</span>
              </div>
            </div>
          )}

          <div className="mt-3 rounded-xl border border-slate-800/80 bg-slate-950/80 p-3 text-[11px] text-slate-400">
            <div className="font-semibold text-slate-300">Expected Mirror Layout</div>
            <pre className="mt-1.5 overflow-x-auto font-mono text-[10px] leading-relaxed text-slate-300">
{`${localMirrorDir || "/data/local-mirror"}/
  overview.json (or json/v1/overview.json)
  releases/<ver>/targets/<target>/<subtarget>/profiles.json
  releases/<ver>/packages/<arch>/base/{Packages.gz,APKINDEX.tar.gz}
  toh.json`}
            </pre>
          </div>

          <div className="mt-3 grid grid-cols-2 gap-3">
            <label className="text-xs font-medium text-slate-300">
              Cache TTL (sec)
              <input
                type="number"
                min={60}
                max={31536000}
                value={cacheTtl}
                onChange={(e) => setCacheTtl(Number(e.target.value))}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="text-xs font-medium text-slate-300">
              HTTP Timeout (sec)
              <input
                type="number"
                min={2}
                max={120}
                step={1}
                value={httpTimeout}
                onChange={(e) => setHttpTimeout(Number(e.target.value))}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
          </div>
        </section>

        {/* Local OpenWrt DB */}
        <section className="rounded-2xl border border-slate-800 bg-slate-900/40 p-5">
          <div className="flex items-center gap-2">
            <Database className="h-4 w-4 text-indigo-400" />
            <h3 className="text-sm font-semibold text-slate-100">
              Local Copy of OpenWrt Hardware DB (toh.json)
            </h3>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Maintain an offline copy of OpenWrt&apos;s Table of Hardware inside the container so device search &amp; profile lookup keep working without internet access.
          </p>

          <label className="mt-3 block text-xs font-medium text-slate-300">
            Local ToH DB File Path
            <input
              type="text"
              value={localTohDbPath}
              onChange={(e) => setLocalTohDbPath(e.target.value)}
              className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
            />
          </label>

          {statusInfo && (
            <div className="mt-3 space-y-1.5 rounded-xl border border-slate-800 bg-slate-950/60 p-3 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-slate-400">Local ToH DB file:</span>
                <span
                  className={
                    statusInfo.local_toh_db_exists ? "text-emerald-300 font-medium" : "text-slate-400"
                  }
                >
                  {statusInfo.local_toh_db_exists
                    ? `Present (${statusInfo.local_toh_db_device_count ?? 0} devices • ${formatBytes(statusInfo.local_toh_db_size_bytes)})`
                    : "Not saved yet"}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-slate-400">Active runtime ToH cache:</span>
                <span className="font-mono text-slate-200">
                  {statusInfo.cached_toh_devices} devices ({statusInfo.cached_toh_source})
                </span>
              </div>
              {statusInfo.local_toh_db_updated_at && (
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">Last snapshot mtime:</span>
                  <span className="font-mono text-[11px] text-slate-400">
                    {new Date(statusInfo.local_toh_db_updated_at).toLocaleString()}
                  </span>
                </div>
              )}
            </div>
          )}

          <div className="mt-4 flex flex-wrap gap-2">
            <button
              type="button"
              onClick={handleSnapshotTohDb}
              disabled={dbActionBusy}
              className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-600/20 px-3 py-2 text-xs font-medium text-indigo-200 hover:bg-indigo-600/35 disabled:opacity-50"
            >
              <Database className="h-3.5 w-3.5" />
              Save Snapshot to Local DB
            </button>
            <button
              type="button"
              onClick={handleLoadLocalTohDb}
              disabled={dbActionBusy}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
            >
              <FolderOpen className="h-3.5 w-3.5" />
              Load Local DB into Cache
            </button>

            <input
              ref={fileInputRef}
              type="file"
              accept=".json,application/json"
              className="hidden"
              onChange={(e) => handleUploadTohFile(e.target.files?.[0])}
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              disabled={dbActionBusy}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
            >
              <Upload className="h-3.5 w-3.5" />
              Upload toh.json
            </button>
          </div>
        </section>
      </div>
    </div>
  );
}
