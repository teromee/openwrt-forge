import { CheckCircle2, Clock, Copy, Download, Globe, Play, RefreshCw, RotateCcw, Terminal, Trash2, XCircle } from "lucide-react";
import { useState } from "react";
import { buildArtifactUrl, deleteBuild, startQemuPreview, startQemuVerify } from "../api/client";
import type { FirmwareBuild, QemuPreviewStatus } from "../types/forge";
import { copyToClipboard } from "../utils/clipboard";
import { QemuConsoleModal } from "./QemuConsoleModal";
import { QemuPreviewBanner } from "./QemuPreviewBanner";

interface Props {
  builds: FirmwareBuild[];
  onRefresh: () => void;
}

export function BuildHistory({ builds, onRefresh }: Props) {
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [activeQemuRunId, setActiveQemuRunId] = useState<string | null>(null);
  const [activeQemuBuildId, setActiveQemuBuildId] = useState<string | null>(null);
  const [launchingBuildId, setLaunchingBuildId] = useState<string | null>(null);
  const [previewLaunchingId, setPreviewLaunchingId] = useState<string | null>(null);
  const [previewStatus, setPreviewStatus] = useState<QemuPreviewStatus | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  async function launchFreshQemu(buildId: string) {
    setLaunchingBuildId(buildId);
    setActionError(null);
    try {
      const run = await startQemuVerify(buildId);
      setActiveQemuBuildId(buildId);
      setActiveQemuRunId(run.id);
      onRefresh();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to start QEMU verification");
    } finally {
      setLaunchingBuildId(null);
    }
  }

  async function handleLaunchWebUi(buildId: string) {
    setPreviewLaunchingId(buildId);
    setActionError(null);
    try {
      const st = await startQemuPreview(buildId);
      setPreviewStatus(st);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to launch Router Web UI");
    } finally {
      setPreviewLaunchingId(null);
    }
  }

  async function handleDeleteBuild(buildId: string) {
    setDeletingId(buildId);
    setActionError(null);
    try {
      await deleteBuild(buildId);
      setConfirmDeleteId(null);
      onRefresh();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to delete build");
    } finally {
      setDeletingId(null);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-base font-semibold text-slate-100">Firmware Build History</h2>
          <p className="text-xs text-slate-400">
            Verified artifacts, SHA-256 checksums, live build progress, and generated `/etc/uci-defaults/99-forge-bootstrap` scripts.
          </p>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </button>
      </div>

      <QemuPreviewBanner externalStatus={previewStatus} onStatusChange={setPreviewStatus} />

      {actionError && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-3 py-2 text-xs text-rose-200">
          {actionError}
        </div>
      )}

      <div className="space-y-3">
        {builds.map((b) => {
          const isExpanded = expandedId === b.id;
          const rep = b.conflict_report_json ?? {};
          const buildError = typeof rep.build_error === "string" ? rep.build_error : null;
          const progressPct =
            typeof rep.progress_pct === "number"
              ? rep.progress_pct
              : b.status === "succeeded" || b.status === "failed"
                ? 100
                : 15;
          const stage = typeof rep.current_stage === "string" ? rep.current_stage : b.status;

          return (
            <div
              key={b.id}
              className="rounded-xl border border-slate-800 bg-slate-900/70 p-4"
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-slate-100">{b.profile}</span>
                    <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                      {b.target}
                    </span>
                    <span className="rounded bg-indigo-500/20 px-2 py-0.5 font-mono text-[11px] text-indigo-300">
                      OpenWrt {b.openwrt_version}
                    </span>
                    <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-slate-400">
                      {b.role} / {b.builder_mode}
                    </span>
                  </div>
                  <div className="mt-1 font-mono text-[11px] text-slate-500">
                    Build ID: {b.id} • {new Date(b.created_at).toLocaleString()}
                  </div>
                </div>

                <div className="flex items-center gap-2">
                  {b.status === "succeeded" ? (
                    <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/20 px-2.5 py-1 text-xs font-medium text-emerald-300">
                      <CheckCircle2 className="h-3.5 w-3.5" /> Succeeded
                    </span>
                  ) : b.status === "failed" ? (
                    <span className="inline-flex items-center gap-1 rounded-full bg-rose-500/20 px-2.5 py-1 text-xs font-medium text-rose-300">
                      <XCircle className="h-3.5 w-3.5" /> Failed
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/20 px-2.5 py-1 text-xs font-medium text-amber-300">
                      <Clock className="h-3.5 w-3.5 animate-pulse" /> {stage} ({progressPct}%)
                    </span>
                  )}
                  {b.qemu_run_id ? (
                    <>
                      <button
                        type="button"
                        onClick={() => {
                          setActiveQemuBuildId(b.id);
                          setActiveQemuRunId(b.qemu_run_id);
                        }}
                        className="inline-flex items-center gap-1 rounded border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1 text-xs font-medium text-indigo-200 hover:bg-indigo-500/25"
                      >
                        <Terminal className="h-3 w-3" />
                        QEMU Console
                      </button>
                      <button
                        type="button"
                        disabled={launchingBuildId === b.id}
                        onClick={() => launchFreshQemu(b.id)}
                        className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-xs font-medium text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-50"
                      >
                        <RotateCcw className={`h-3 w-3 ${launchingBuildId === b.id ? "animate-spin" : ""}`} />
                        {launchingBuildId === b.id ? "Starting..." : "Re-run QEMU"}
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      disabled={launchingBuildId === b.id}
                      onClick={() => launchFreshQemu(b.id)}
                      className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-xs font-medium text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-50"
                    >
                      <Play className="h-3 w-3" />
                      {launchingBuildId === b.id ? "Starting..." : "Run QEMU"}
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={previewLaunchingId === b.id}
                    onClick={() => handleLaunchWebUi(b.id)}
                    className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 text-xs font-medium text-sky-200 hover:bg-sky-500/25 disabled:opacity-50"
                    title="Boot this image in QEMU and expose its OpenWrt LuCI Web UI on http://localhost:8085"
                  >
                    <Globe className="h-3 w-3" />
                    {previewLaunchingId === b.id ? "Launching..." : "Router Web UI"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setExpandedId(isExpanded ? null : b.id)}
                    className="rounded border border-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-800"
                  >
                    {isExpanded ? "Hide Details" : "Inspect"}
                  </button>
                  {confirmDeleteId === b.id ? (
                    <div className="inline-flex items-center gap-1">
                      <button
                        type="button"
                        disabled={deletingId === b.id}
                        onClick={() => handleDeleteBuild(b.id)}
                        className="rounded bg-rose-600 px-2 py-1 text-xs font-medium text-white hover:bg-rose-500 disabled:opacity-50"
                      >
                        {deletingId === b.id ? "Deleting..." : "Confirm"}
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(null)}
                        className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:bg-slate-800"
                      >
                        Cancel
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setConfirmDeleteId(b.id)}
                      className="inline-flex items-center gap-1 rounded border border-rose-500/30 bg-rose-500/10 px-2 py-1 text-xs text-rose-300 hover:bg-rose-500/20"
                      title="Delete build and artifacts"
                    >
                      <Trash2 className="h-3 w-3" />
                      Delete
                    </button>
                  )}
                </div>
              </div>

              {(b.status === "queued" || b.status === "building") && (
                <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-slate-800">
                  <div
                    className="h-full rounded-full bg-gradient-to-r from-indigo-500 via-sky-400 to-indigo-400 transition-all duration-500"
                    style={{ width: `${Math.max(8, progressPct)}%` }}
                  />
                </div>
              )}

              {buildError && (
                <div className="mt-3 rounded border border-rose-500/30 bg-rose-950/30 p-2.5 font-mono text-xs text-rose-300">
                  {buildError}
                </div>
              )}

              {Boolean(rep.image_filter_fallback) && (
                <div className="mt-3 rounded border border-amber-500/40 bg-amber-950/30 p-2.5 text-xs text-amber-200">
                  {typeof rep.image_filter_fallback_note === "string"
                    ? rep.image_filter_fallback_note
                    : "Artifact filtering fell back to all returned image types. Verify the exact image type badge below before flashing."}
                </div>
              )}

              {b.artifacts_json.length > 0 && (
                <div className="mt-3 space-y-1.5">
                  {b.artifacts_json.map((art) => (
                    <div
                      key={art.filename}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-950/70 px-3 py-2 text-xs"
                    >
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="truncate font-mono text-slate-200">{art.filename}</span>
                          <span className="rounded bg-indigo-500/20 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-indigo-300">
                            {art.image_type || "unknown"}
                          </span>
                        </div>
                        <div className="font-mono text-[10px] text-slate-500">
                          SHA-256: {art.sha256} ({Math.round(art.size_bytes / 1024)} KB)
                        </div>
                      </div>
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={async () => {
                            const ok = await copyToClipboard(art.sha256);
                            if (!ok) {
                              setActionError("Clipboard write blocked by browser. Copy the SHA-256 manually.");
                            }
                          }}
                          className="inline-flex items-center gap-1 rounded bg-slate-800 px-2 py-1 text-slate-300 hover:bg-slate-700"
                        >
                          <Copy className="h-3 w-3" /> SHA
                        </button>
                        <a
                          href={buildArtifactUrl(b.id, art.filename)}
                          className="inline-flex items-center gap-1 rounded bg-indigo-600 px-2.5 py-1 font-medium text-white hover:bg-indigo-500"
                        >
                          <Download className="h-3 w-3" /> Download
                        </a>
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {isExpanded && (
                <div className="mt-4 space-y-3 border-t border-slate-800 pt-3 text-xs">
                  <div>
                    <div className="mb-1 font-semibold text-slate-300">Resolved Packages</div>
                    <code className="block rounded bg-slate-950 p-2 font-mono text-[11px] text-indigo-300">
                      {b.resolved_packages_json.join(" ") || "(defaults)"}
                    </code>
                  </div>
                  {b.has_uci_defaults && (
                    <div className="rounded bg-slate-950 px-3 py-2 text-[11px] text-slate-300">
                      First-boot `/etc/uci-defaults/99-forge-bootstrap` embedded (
                      <span className="font-mono text-emerald-300">
                        {b.uci_defaults_size_bytes ?? "?"} UTF-8 bytes
                      </span>
                      ; contents redacted from API responses because script may embed passwords/PSK/tokens).
                    </div>
                  )}
                </div>
              )}
            </div>
          );
        })}

        {builds.length === 0 && (
          <div className="rounded-xl border border-dashed border-slate-800 p-10 text-center text-sm text-slate-500">
            No firmware builds yet. Use the Simple Wizard or Advanced Builder to create your first image.
          </div>
        )}
      </div>

      <QemuConsoleModal
        runId={activeQemuRunId}
        buildId={activeQemuBuildId}
        onRunStarted={(newRunId) => {
          setActiveQemuRunId(newRunId);
          onRefresh();
        }}
        onClose={() => {
          setActiveQemuRunId(null);
          setActiveQemuBuildId(null);
          onRefresh();
        }}
      />
    </div>
  );
}
