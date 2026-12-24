import {
  Activity,
  Check,
  Copy,
  FileCode2,
  KeyRound,
  Pencil,
  Plus,
  Router,
  Save,
  Send,
  Server,
  Trash2,
  Wand2,
  X,
} from "lucide-react";
import { useState } from "react";
import {
  adoptDevice,
  createSite,
  deleteDevice,
  deleteSite,
  pushDeviceConfig,
  rotateSiteToken,
  updateDevice,
  updateSite,
} from "../api/client";
import type {
  AdoptionEventRecord,
  ConfigTemplate,
  DeviceRecord,
  Site,
  SiteCreateResponse,
} from "../types/forge";
import { copyToClipboard } from "../utils/clipboard";
import { TemplatesPanel } from "./TemplatesPanel";

interface Props {
  sites: Site[];
  devices: DeviceRecord[];
  templates: ConfigTemplate[];
  events: AdoptionEventRecord[];
  onRefresh: () => void;
  onUseInBuilder: (site: Site, token?: string) => void;
}

const DOCKER_QEMU_CONTROLLER_URL = "http://10.0.2.2:8000";

export function SitesPanel({
  sites,
  devices,
  templates,
  events,
  onRefresh,
  onUseInBuilder,
}: Props) {
  const [subTab, setSubTab] = useState<"fleet" | "templates">("fleet");
  const [name, setName] = useState("");
  const [controllerUrl, setControllerUrl] = useState(DOCKER_QEMU_CONTROLLER_URL);
  const [countryCode, setCountryCode] = useState("US");
  const [autoAdopt, setAutoAdopt] = useState(true);
  const [revealedToken, setRevealedToken] = useState<SiteCreateResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [busyDeviceId, setBusyDeviceId] = useState<string | null>(null);

  // Inline edit & delete confirmation state
  const [editingId, setEditingId] = useState<string | null>(null);
  const [confirmDeleteSiteId, setConfirmDeleteSiteId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editUrl, setEditUrl] = useState("");
  const [editCountry, setEditCountry] = useState("US");
  const [editTimezone, setEditTimezone] = useState("UTC");
  const [editAutoAdopt, setEditAutoAdopt] = useState(false);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    setSaving(true);
    setError(null);
    try {
      const created = await createSite({
        name: name.trim(),
        timezone: "UTC",
        country_code: countryCode.trim().toUpperCase() || "US",
        controller_url: controllerUrl.trim(),
        auto_adopt: autoAdopt,
      });
      setRevealedToken(created);
      setName("");
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create site");
    } finally {
      setSaving(false);
    }
  }

  function startEdit(site: Site) {
    setEditingId(site.id);
    setEditName(site.name);
    setEditUrl(site.controller_url);
    setEditCountry(site.country_code);
    setEditTimezone(site.timezone);
    setEditAutoAdopt(site.auto_adopt);
    setError(null);
  }

  async function handleSaveEdit(siteId: string) {
    setError(null);
    try {
      await updateSite(siteId, {
        name: editName.trim(),
        controller_url: editUrl.trim(),
        country_code: editCountry.trim().toUpperCase() || "US",
        timezone: editTimezone.trim() || "UTC",
        auto_adopt: editAutoAdopt,
      });
      setEditingId(null);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update site");
    }
  }

  async function handleRotateToken(siteId: string) {
    setError(null);
    try {
      const rotated = await rotateSiteToken(siteId);
      setRevealedToken(rotated);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to rotate token");
    }
  }

  async function handleDelete(siteId: string) {
    setError(null);
    try {
      await deleteSite(siteId);
      if (editingId === siteId) setEditingId(null);
      if (confirmDeleteSiteId === siteId) setConfirmDeleteSiteId(null);
      if (revealedToken?.id === siteId) setRevealedToken(null);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete site");
    }
  }

  return (
    <div className="space-y-6">
      {/* Sub-tab switch */}
      <div className="inline-flex rounded-xl border border-slate-800 bg-slate-900 p-1 text-xs">
        <button
          type="button"
          onClick={() => setSubTab("fleet")}
          className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 font-medium transition ${
            subTab === "fleet"
              ? "bg-indigo-600 text-white"
              : "text-slate-400 hover:text-slate-200"
          }`}
        >
          <Server className="h-3.5 w-3.5" />
          Sites ({sites.length}) &amp; Devices ({devices.length})
        </button>
        <button
          type="button"
          onClick={() => setSubTab("templates")}
          className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 font-medium transition ${
            subTab === "templates"
              ? "bg-indigo-600 text-white"
              : "text-slate-400 hover:text-slate-200"
          }`}
        >
          <FileCode2 className="h-3.5 w-3.5" />
          Config Templates ({templates.length})
        </button>
      </div>

      {subTab === "templates" ? (
        <TemplatesPanel sites={sites} templates={templates} onRefresh={onRefresh} />
      ) : (
        <>
          {/* Create New Site */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-base font-semibold text-slate-100">Create Fleet Site</h2>
                <p className="mt-1 text-xs text-slate-400">
                  Sites group adopted routers, APs, and mesh nodes with a shared enrollment token. Use{" "}
                  <code className="text-indigo-300">{DOCKER_QEMU_CONTROLLER_URL}</code> for Docker QEMU testing or your host LAN IP for physical routers.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setControllerUrl(DOCKER_QEMU_CONTROLLER_URL)}
                className="rounded-lg border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-1 font-mono text-[11px] text-indigo-300 hover:bg-indigo-500/20"
              >
                Use Docker QEMU URL
              </button>
            </div>

            <form onSubmit={handleCreate} className="mt-4 grid gap-3 md:grid-cols-4">
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Site name (e.g. Home Lab)"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
                required
              />
              <input
                value={controllerUrl}
                onChange={(e) => setControllerUrl(e.target.value)}
                placeholder="Controller URL"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
              <div className="flex items-center gap-3">
                <input
                  value={countryCode}
                  onChange={(e) => setCountryCode(e.target.value)}
                  maxLength={2}
                  placeholder="US"
                  className="w-20 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm uppercase text-slate-100"
                />
                <label className="flex items-center gap-2 text-xs text-slate-300">
                  <input
                    type="checkbox"
                    checked={autoAdopt}
                    onChange={(e) => setAutoAdopt(e.target.checked)}
                    className="rounded border-slate-600 bg-slate-900 text-indigo-500"
                  />
                  Auto-Adopt
                </label>
              </div>
              <button
                type="submit"
                disabled={saving}
                className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
              >
                <Plus className="h-4 w-4" />
                {saving ? "Creating..." : "Create Site"}
              </button>
            </form>

            {error && <p className="mt-3 text-xs text-rose-400">{error}</p>}

            {revealedToken && (
              <div className="mt-4 rounded-lg border border-emerald-500/40 bg-emerald-950/30 p-3.5 text-xs">
                <div className="font-semibold text-emerald-300">
                  Enrollment token for &ldquo;{revealedToken.name}&rdquo; (encrypted at rest — auto-fills in Builder Step 4):
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <code className="flex-1 rounded bg-slate-950 px-2.5 py-1.5 font-mono text-emerald-200">
                    {revealedToken.enrollment_token}
                  </code>
                  <button
                    type="button"
                    onClick={async () => {
                      const ok = await copyToClipboard(revealedToken.enrollment_token);
                      if (!ok) {
                        setError("Clipboard write blocked by browser. Copy the enrollment token manually.");
                      }
                    }}
                    className="inline-flex items-center gap-1 rounded bg-slate-800 px-2.5 py-1.5 text-slate-200 hover:bg-slate-700"
                  >
                    <Copy className="h-3.5 w-3.5" />
                    Copy
                  </button>
                  <button
                    type="button"
                    onClick={() => onUseInBuilder(revealedToken, revealedToken.enrollment_token)}
                    className="inline-flex items-center gap-1 rounded bg-indigo-600 px-2.5 py-1.5 font-medium text-white hover:bg-indigo-500"
                  >
                    <Wand2 className="h-3.5 w-3.5" />
                    Bind to Builder
                  </button>
                </div>
              </div>
            )}
          </div>

          {/* Editable Site Cards */}
          <div className="grid gap-3 md:grid-cols-2">
            {sites.map((site) => {
              const isEditing = editingId === site.id;
              return (
                <div
                  key={site.id}
                  className={`rounded-xl border p-4 transition ${
                    isEditing
                      ? "border-indigo-500 bg-slate-900"
                      : "border-slate-800 bg-slate-900/70 hover:border-slate-700"
                  }`}
                >
                  {isEditing ? (
                    <div className="space-y-3">
                      <div className="flex items-center justify-between">
                        <span className="text-xs font-semibold text-indigo-300">Edit Site</span>
                        <button
                          type="button"
                          onClick={() => setEditingId(null)}
                          className="text-slate-400 hover:text-slate-200"
                        >
                          <X className="h-4 w-4" />
                        </button>
                      </div>
                      <div className="grid gap-2 md:grid-cols-2">
                        <input
                          value={editName}
                          onChange={(e) => setEditName(e.target.value)}
                          placeholder="Site name"
                          className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
                        />
                        <input
                          value={editUrl}
                          onChange={(e) => setEditUrl(e.target.value)}
                          placeholder="Controller URL"
                          className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
                        />
                        <input
                          value={editCountry}
                          maxLength={2}
                          onChange={(e) => setEditCountry(e.target.value.toUpperCase())}
                          placeholder="US"
                          className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs uppercase text-slate-100"
                        />
                        <input
                          value={editTimezone}
                          onChange={(e) => setEditTimezone(e.target.value)}
                          placeholder="UTC"
                          className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
                        />
                      </div>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <label className="flex items-center gap-2 text-xs text-slate-300">
                          <input
                            type="checkbox"
                            checked={editAutoAdopt}
                            onChange={(e) => setEditAutoAdopt(e.target.checked)}
                          />
                          Auto-Adopt new devices
                        </label>
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => setEditUrl(DOCKER_QEMU_CONTROLLER_URL)}
                            className="rounded border border-slate-700 px-2 py-1 font-mono text-[10px] text-indigo-300 hover:bg-slate-800"
                          >
                            Docker URL
                          </button>
                          <button
                            type="button"
                            onClick={() => handleSaveEdit(site.id)}
                            className="inline-flex items-center gap-1 rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
                          >
                            <Save className="h-3.5 w-3.5" /> Save Changes
                          </button>
                        </div>
                      </div>
                    </div>
                  ) : (
                    <div className="space-y-3">
                      <div className="flex items-start justify-between gap-2">
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <Server className="h-4 w-4 text-indigo-400" />
                            <span className="font-semibold text-slate-100">{site.name}</span>
                            <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
                              {site.country_code}
                            </span>
                            {site.auto_adopt && (
                              <span className="rounded bg-emerald-500/20 px-2 py-0.5 text-[11px] text-emerald-300">
                                Auto-Adopt
                              </span>
                            )}
                          </div>
                          <div className="font-mono text-xs text-slate-400">
                            {site.controller_url}
                          </div>
                          <div className="font-mono text-[11px] text-slate-500">
                            ID: {site.id} • TZ: {site.timezone}
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteSiteId(site.id)}
                          className="rounded p-1.5 text-slate-500 hover:bg-slate-800 hover:text-rose-400"
                          title="Delete site"
                        >
                          <Trash2 className="h-4 w-4" />
                        </button>
                      </div>

                      {confirmDeleteSiteId === site.id && (
                        <div className="space-y-2 rounded-lg border border-rose-500/40 bg-rose-950/30 p-2.5 text-xs text-rose-200">
                          <div>
                            Delete site &ldquo;{site.name}&rdquo;? This will also remove{" "}
                            <strong className="text-rose-100">
                              {devices.filter((d) => d.site_id === site.id).length} device(s)
                            </strong>{" "}
                            and{" "}
                            <strong className="text-rose-100">
                              {templates.filter((t) => t.site_id === site.id).length} template(s)
                            </strong>
                            . Historical adoption events are preserved.
                          </div>
                          <div className="flex justify-end gap-2">
                            <button
                              type="button"
                              onClick={() => setConfirmDeleteSiteId(null)}
                              className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-200 hover:bg-slate-800"
                            >
                              Cancel
                            </button>
                            <button
                              type="button"
                              onClick={() => handleDelete(site.id)}
                              className="rounded bg-rose-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-rose-500"
                            >
                              Confirm Delete Site
                            </button>
                          </div>
                        </div>
                      )}

                      <div className="flex flex-wrap gap-2 border-t border-slate-800 pt-2.5 text-xs">
                        <button
                          type="button"
                          onClick={() => startEdit(site)}
                          className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-200 hover:bg-slate-800"
                        >
                          <Pencil className="h-3 w-3" /> Edit
                        </button>
                        <button
                          type="button"
                          onClick={() => handleRotateToken(site.id)}
                          className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-200 hover:bg-slate-800"
                        >
                          <KeyRound className="h-3 w-3" /> Rotate Token
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            onUseInBuilder(
                              site,
                              revealedToken?.id === site.id ? revealedToken.enrollment_token : undefined
                            )
                          }
                          className="ml-auto inline-flex items-center gap-1 rounded bg-indigo-600/20 px-2.5 py-1 font-medium text-indigo-300 hover:bg-indigo-600/30"
                        >
                          <Wand2 className="h-3 w-3" /> Use in Builder
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
            {sites.length === 0 && (
              <div className="col-span-2 rounded-xl border border-dashed border-slate-800 p-8 text-center text-sm text-slate-500">
                No sites yet. Create your first site above to bind built images to your Fleet Controller.
              </div>
            )}
          </div>

          {/* Discovered & Adopted Fleet Devices */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <div className="mb-3 flex items-center justify-between">
              <div>
                <h2 className="text-base font-semibold text-slate-100">
                  Fleet Devices ({devices.length})
                </h2>
                <p className="text-xs text-slate-400">
                  Routers and APs informing `/api/v1/agent/inform` appear here for one-click adoption, template assignment, and safe UCI config pushes.
                </p>
              </div>
            </div>

            {devices.length === 0 ? (
              <div className="rounded-lg border border-dashed border-slate-800 p-6 text-center text-xs text-slate-500">
                No devices have informed yet. Launch an adoption-enabled build via <strong>Router Web UI</strong> or flash a router to see it check in live here.
              </div>
            ) : (
              <div className="space-y-2.5">
                {devices.map((dev) => {
                  const siteTpls = templates.filter((t) => t.site_id === dev.site_id);
                  const synced = dev.config_version_applied >= dev.config_version_desired;
                  return (
                    <div
                      key={dev.id}
                      className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-950/70 px-4 py-3 text-xs"
                    >
                      <div className="flex items-center gap-3">
                        <Router className="h-4 w-4 text-indigo-400" />
                        <div>
                          <div className="flex flex-wrap items-center gap-2 font-semibold text-slate-100">
                            <span>{dev.hostname}</span>
                            <span className="font-mono font-normal text-slate-400">
                              ({dev.mac_address})
                            </span>
                            <span
                              className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${
                                synced
                                  ? "bg-emerald-500/15 text-emerald-300"
                                  : "bg-amber-500/15 text-amber-300"
                              }`}
                            >
                              {synced
                                ? `v${dev.config_version_applied} Synced`
                                : `v${dev.config_version_applied} → v${dev.config_version_desired} Pending`}
                            </span>
                          </div>
                          <div className="font-mono text-[11px] text-slate-500">
                            {dev.hardware_profile} • OpenWrt {dev.openwrt_version} •{" "}
                            {dev.ip_address ?? "no IP"} • Role: {dev.role}
                          </div>
                        </div>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <select
                          value={dev.template_id ?? ""}
                          disabled={busyDeviceId === dev.id}
                          onChange={async (e) => {
                            setBusyDeviceId(dev.id);
                            setError(null);
                            try {
                              await updateDevice(dev.id, {
                                template_id: e.target.value || null,
                                clear_template: !e.target.value,
                              });
                              onRefresh();
                            } catch (err) {
                              setError(
                                err instanceof Error ? err.message : "Failed to assign template"
                              );
                            } finally {
                              setBusyDeviceId(null);
                            }
                          }}
                          className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-200"
                        >
                          <option value="">Template: None</option>
                          {siteTpls.map((t) => (
                            <option key={t.id} value={t.id}>
                              {t.name} (v{t.version})
                            </option>
                          ))}
                        </select>
                        <span
                          className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                            dev.adoption_state === "online" || dev.adoption_state === "adopted"
                              ? "bg-emerald-500/20 text-emerald-300"
                              : dev.adoption_state === "pending_adoption" ||
                                  dev.adoption_state === "adopting" ||
                                  dev.adoption_state === "provisioning"
                                ? "bg-amber-500/20 text-amber-300"
                                : dev.adoption_state === "degraded" ||
                                    dev.adoption_state === "error"
                                  ? "bg-rose-500/20 text-rose-300"
                                  : "bg-indigo-500/20 text-indigo-300"
                          }`}
                        >
                          {dev.adoption_state}
                        </span>
                        {dev.adoption_state === "pending_adoption" ? (
                          <button
                            type="button"
                            disabled={busyDeviceId === dev.id}
                            onClick={async () => {
                              setBusyDeviceId(dev.id);
                              setError(null);
                              try {
                                await adoptDevice(dev.id, {
                                  template_id: dev.template_id ?? undefined,
                                });
                                onRefresh();
                              } catch (err) {
                                setError(
                                  err instanceof Error ? err.message : "Failed to adopt device"
                                );
                              } finally {
                                setBusyDeviceId(null);
                              }
                            }}
                            className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
                          >
                            <Check className="h-3 w-3" /> Adopt
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={busyDeviceId === dev.id}
                            onClick={async () => {
                              setBusyDeviceId(dev.id);
                              setError(null);
                              try {
                                await pushDeviceConfig(dev.id);
                                onRefresh();
                              } catch (err) {
                                setError(
                                  err instanceof Error ? err.message : "Failed to push config"
                                );
                              } finally {
                                setBusyDeviceId(null);
                              }
                            }}
                            className="inline-flex items-center gap-1 rounded border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1 font-medium text-indigo-200 hover:bg-indigo-500/25 disabled:opacity-50"
                          >
                            <Send className="h-3 w-3" /> Push Config
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={async () => {
                            setError(null);
                            try {
                              await deleteDevice(dev.id);
                              onRefresh();
                            } catch (err) {
                              setError(
                                err instanceof Error ? err.message : "Failed to delete device"
                              );
                            }
                          }}
                          className="rounded p-1 text-slate-500 hover:bg-slate-800 hover:text-rose-400"
                          title="Forget device"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Fleet Audit Events */}
          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <div className="mb-3 flex items-center gap-2">
              <Activity className="h-4 w-4 text-indigo-400" />
              <h2 className="text-sm font-semibold text-slate-100">
                Fleet Audit Events ({events.length})
              </h2>
            </div>
            {events.length === 0 ? (
              <p className="text-xs text-slate-500">
                Adoption approvals, config pushes, rollbacks, and template updates will stream here.
              </p>
            ) : (
              <div className="max-h-56 space-y-1.5 overflow-y-auto pr-1 text-xs">
                {events.map((ev) => (
                  <div
                    key={ev.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-slate-950/60 px-3 py-2"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase ${
                          ev.severity === "error"
                            ? "bg-rose-500/20 text-rose-300"
                            : ev.severity === "warning"
                              ? "bg-amber-500/20 text-amber-300"
                              : "bg-indigo-500/20 text-indigo-300"
                        }`}
                      >
                        {ev.event_type}
                      </span>
                      <span className="font-medium text-slate-200">
                        {ev.device_hostname ?? "Fleet"}
                      </span>
                      <span className="font-mono text-[11px] text-slate-400">
                        {Object.entries(ev.payload_json ?? {})
                          .filter(([, v]) => v !== "" && v !== null && v !== undefined)
                          .map(([k, v]) => `${k}=${String(v)}`)
                          .join(" • ")}
                      </span>
                    </div>
                    <span className="font-mono text-[10px] text-slate-500">
                      {new Date(ev.created_at).toLocaleTimeString()}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
