import { CheckCircle2, Copy, Download, Loader2, Play, RotateCcw, Terminal, XCircle } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { buildArtifactUrl, buildWsUrl, getBuild, startQemuVerify } from "../api/client";
import type { BuildArtifact, FirmwareBuild } from "../types/forge";
import { copyToClipboard } from "../utils/clipboard";
import { QemuConsoleModal } from "./QemuConsoleModal";

interface Props {
  build: FirmwareBuild;
  onUpdated?: (build: FirmwareBuild) => void;
}

const STAGES = [
  { key: "submitting", label: "Submit to ASU" },
  { key: "building", label: "Build OpenWrt Image" },
  { key: "downloading", label: "Download & Verify SHA-256" },
  { key: "succeeded", label: "Ready to Flash" },
];

function stageIndex(stage: string): number {
  if (stage === "succeeded") return 3;
  if (stage === "downloading" || stage === "verifying") return 2;
  if (stage === "building") return 1;
  return 0;
}

export function BuildProgressCard({ build, onUpdated }: Props) {
  const initialReport = build.conflict_report_json ?? {};
  const [status, setStatus] = useState<string>(build.status);
  const [stage, setStage] = useState<string>(
    typeof initialReport.current_stage === "string" ? initialReport.current_stage : build.status
  );
  const [progressPct, setProgressPct] = useState<number>(
    typeof initialReport.progress_pct === "number"
      ? initialReport.progress_pct
      : build.status === "succeeded" || build.status === "failed"
        ? 100
        : 8
  );
  const [logs, setLogs] = useState<string[]>(
    Array.isArray(initialReport.build_logs) ? (initialReport.build_logs as string[]) : []
  );
  const [artifacts, setArtifacts] = useState<BuildArtifact[]>(build.artifacts_json ?? []);
  const [errorMsg, setErrorMsg] = useState<string | null>(
    typeof initialReport.build_error === "string" ? initialReport.build_error : null
  );
  const [qemuRunId, setQemuRunId] = useState<string | null>(build.qemu_run_id);
  const [showQemuModal, setShowQemuModal] = useState(false);
  const [startingQemu, setStartingQemu] = useState(false);
  const logContainerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (logContainerRef.current) {
      logContainerRef.current.scrollTop = logContainerRef.current.scrollHeight;
    }
  }, [logs]);

  useEffect(() => {
    setStatus(build.status);
    setArtifacts(build.artifacts_json ?? []);
    setQemuRunId(build.qemu_run_id);
    const rep = build.conflict_report_json ?? {};
    if (typeof rep.current_stage === "string") setStage(rep.current_stage);
    if (typeof rep.progress_pct === "number") setProgressPct(rep.progress_pct);
    if (Array.isArray(rep.build_logs)) setLogs(rep.build_logs as string[]);
    if (typeof rep.build_error === "string") setErrorMsg(rep.build_error);
  }, [build]);

  useEffect(() => {
    if (status === "succeeded" || status === "failed") return;

    let cancelled = false;
    const ws = new WebSocket(buildWsUrl(build.id));

    ws.onmessage = (evt) => {
      if (cancelled) return;
      try {
        const msg = JSON.parse(evt.data);
        if (msg.status) setStatus(msg.status);
        if (msg.stage) setStage(msg.stage);
        if (typeof msg.progress_pct === "number") setProgressPct(msg.progress_pct);
        if (Array.isArray(msg.logs) && msg.logs.length > 0) {
          setLogs(msg.logs);
        } else if (msg.message) {
          const ts = new Date().toISOString().slice(11, 19);
          const rawMsg = String(msg.message);
          const pctLabel =
            typeof msg.progress_pct === "number" &&
            msg.status !== "failed" &&
            !rawMsg.startsWith("[")
              ? `[${msg.progress_pct}%] `
              : "";
          setLogs((prev) => [...prev.slice(-49), `[${ts}] ${pctLabel}${rawMsg}`]);
        }
        if (Array.isArray(msg.artifacts) && msg.artifacts.length > 0) {
          setArtifacts(msg.artifacts);
        }
        if (msg.status === "failed" && msg.message) {
          setErrorMsg(msg.message);
        }
      } catch {
        // ignore malformed message
      }
    };

    // Fallback HTTP poll every 2s so progress never stalls if WebSocket closes
    const timer = window.setInterval(() => {
      getBuild(build.id)
        .then((fresh) => {
          if (cancelled) return;
          setStatus(fresh.status);
          setArtifacts(fresh.artifacts_json ?? []);
          const rep = fresh.conflict_report_json ?? {};
          if (typeof rep.current_stage === "string") setStage(rep.current_stage);
          if (typeof rep.progress_pct === "number") setProgressPct(rep.progress_pct);
          if (Array.isArray(rep.build_logs)) setLogs(rep.build_logs as string[]);
          if (typeof rep.build_error === "string") setErrorMsg(rep.build_error);
          if (fresh.qemu_run_id) setQemuRunId(fresh.qemu_run_id);
          if (fresh.status === "succeeded" || fresh.status === "failed") {
            onUpdated?.(fresh);
            window.clearInterval(timer);
          }
        })
        .catch(() => {});
    }, 2000);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
      ws.close();
    };
  }, [build.id, status, onUpdated]);

  const currentIdx = stageIndex(stage);
  const isFailed = status === "failed";
  const isDone = status === "succeeded";

  return (
    <div className="space-y-4 rounded-xl border border-indigo-500/30 bg-slate-900/90 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          {isDone ? (
            <CheckCircle2 className="h-5 w-5 text-emerald-400" />
          ) : isFailed ? (
            <XCircle className="h-5 w-5 text-rose-400" />
          ) : (
            <Loader2 className="h-5 w-5 animate-spin text-indigo-400" />
          )}
          <div>
            <div className="text-sm font-semibold text-slate-100">
              {isDone
                ? "Firmware Build Complete"
                : isFailed
                  ? "Firmware Build Failed"
                  : `Building OpenWrt ${build.openwrt_version} (${build.profile})`}
            </div>
            <div className="font-mono text-[11px] text-slate-400">
              Stage: {stage} • Build ID: {build.id.slice(0, 8)}
            </div>
          </div>
        </div>
        <span className="font-mono text-sm font-semibold text-indigo-300">
          {progressPct}%
        </span>
      </div>

      {/* Animated Progress Bar */}
      <div className="h-2.5 w-full overflow-hidden rounded-full bg-slate-800">
        <div
          className={`h-full rounded-full transition-all duration-500 ${
            isFailed
              ? "bg-rose-500"
              : isDone
                ? "bg-emerald-500"
                : "bg-gradient-to-r from-indigo-500 via-sky-400 to-indigo-400"
          }`}
          style={{ width: `${Math.max(5, Math.min(100, progressPct))}%` }}
        />
      </div>

      {/* 4-Stage Milestone Pills */}
      <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
        {STAGES.map((st, idx) => {
          const completed = isDone || (!isFailed && idx < currentIdx);
          const active = !isDone && !isFailed && idx === currentIdx;
          return (
            <div
              key={st.key}
              className={`rounded-lg border px-2.5 py-1.5 text-[11px] font-medium ${
                completed
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                  : active
                    ? "border-indigo-500/50 bg-indigo-500/15 text-indigo-200"
                    : "border-slate-800 bg-slate-950/50 text-slate-500"
              }`}
            >
              {idx + 1}. {st.label}
            </div>
          );
        })}
      </div>

      {errorMsg && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 p-3 font-mono text-xs text-rose-300">
          {errorMsg}
        </div>
      )}

      {/* Live Build Log */}
      {logs.length > 0 && (
        <div
          ref={logContainerRef}
          className="max-h-36 overflow-y-auto rounded-lg border border-slate-800 bg-slate-950 p-3 font-mono text-[11px] text-emerald-300"
        >
          {logs.map((line, i) => (
            <div key={i}>{line}</div>
          ))}
        </div>
      )}

      {/* Downloadable Artifacts */}
      {artifacts.length > 0 && (
        <div className="space-y-1.5 border-t border-slate-800 pt-3">
          {Boolean(build.conflict_report_json?.image_filter_fallback) && (
            <div className="rounded-lg border border-amber-500/40 bg-amber-950/30 px-3 py-2 text-xs text-amber-200">
              {typeof build.conflict_report_json?.image_filter_fallback_note === "string"
                ? build.conflict_report_json.image_filter_fallback_note
                : "Artifact filtering fell back to all returned image types. Verify the exact image type badge below before flashing."}
            </div>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-semibold text-emerald-300">
              Verified Firmware Artifacts ({artifacts.length})
            </div>
            <div className="flex items-center gap-2">
              {qemuRunId && (
                <button
                  type="button"
                  onClick={() => setShowQemuModal(true)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-3 py-1 text-xs font-medium text-indigo-200 hover:bg-indigo-500/25"
                >
                  <Terminal className="h-3.5 w-3.5" />
                  View QEMU Console
                </button>
              )}
              <button
                type="button"
                disabled={startingQemu}
                onClick={async () => {
                  setStartingQemu(true);
                  try {
                    const run = await startQemuVerify(build.id);
                    setQemuRunId(run.id);
                    setShowQemuModal(true);
                    onUpdated?.({ ...build, qemu_run_id: run.id });
                  } catch (err) {
                    setErrorMsg(
                      err instanceof Error ? err.message : "Failed to start QEMU verification"
                    );
                  } finally {
                    setStartingQemu(false);
                  }
                }}
                className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3 py-1 text-xs font-medium text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-50"
              >
                {qemuRunId ? (
                  <RotateCcw className={`h-3.5 w-3.5 ${startingQemu ? "animate-spin" : ""}`} />
                ) : (
                  <Play className="h-3.5 w-3.5" />
                )}
                {startingQemu ? "Starting QEMU..." : qemuRunId ? "Re-run QEMU" : "Run QEMU"}
              </button>
            </div>
          </div>
          {artifacts.map((art) => (
            <div
              key={art.filename}
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-950 px-3 py-2 text-xs"
            >
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="truncate font-mono text-slate-100">{art.filename}</span>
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
                      setErrorMsg("Clipboard write blocked by browser. Copy the SHA-256 manually.");
                    }
                  }}
                  className="inline-flex items-center gap-1 rounded bg-slate-800 px-2 py-1 text-slate-300 hover:bg-slate-700"
                >
                  <Copy className="h-3 w-3" /> SHA
                </button>
                <a
                  href={buildArtifactUrl(build.id, art.filename)}
                  className="inline-flex items-center gap-1 rounded bg-indigo-600 px-2.5 py-1 font-medium text-white hover:bg-indigo-500"
                >
                  <Download className="h-3 w-3" /> Download
                </a>
              </div>
            </div>
          ))}
        </div>
      )}
      <QemuConsoleModal
        runId={showQemuModal ? qemuRunId : null}
        buildId={build.id}
        onRunStarted={(newId) => {
          setQemuRunId(newId);
          onUpdated?.({ ...build, qemu_run_id: newId });
        }}
        onClose={() => setShowQemuModal(false)}
      />
    </div>
  );
}
