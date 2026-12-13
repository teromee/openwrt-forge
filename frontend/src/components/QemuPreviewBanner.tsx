import { Copy, ExternalLink, Globe, Loader2, Square, Terminal, XCircle } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { getQemuPreviewStatus, stopQemuPreview } from "../api/client";
import type { QemuPreviewStatus } from "../types/forge";
import { copyToClipboard } from "../utils/clipboard";

interface Props {
  externalStatus?: QemuPreviewStatus | null;
  onStatusChange?: (status: QemuPreviewStatus) => void;
}

const PREVIEW_STAGES = [
  { key: "prepare", label: "1. Prepare Image", minPct: 0 },
  { key: "boot", label: "2. Boot OpenWrt OS", minPct: 30 },
  { key: "luci", label: "3. Start LuCI Web UI", minPct: 75 },
  { key: "ready", label: "4. Live on :8085", minPct: 100 },
];

export function QemuPreviewBanner({ externalStatus, onStatusChange }: Props) {
  const [preview, setPreview] = useState<QemuPreviewStatus | null>(externalStatus ?? null);
  const [stopping, setStopping] = useState(false);
  const [showLogsOverride, setShowLogsOverride] = useState<boolean | null>(null);
  const logContainerRef = useRef<HTMLPreElement | null>(null);
  const prevBootingRef = useRef<boolean>(false);
  const prevBuildIdRef = useRef<string | null>(null);

  useEffect(() => {
    if (externalStatus) {
      setPreview(externalStatus);
    }
  }, [externalStatus]);

  useEffect(() => {
    let active = true;
    const fetchStatus = () => {
      getQemuPreviewStatus()
        .then((st) => {
          if (!active) return;
          setPreview(st);
          onStatusChange?.(st);
        })
        .catch(() => {});
    };

    fetchStatus();
    const timer = window.setInterval(fetchStatus, 1500);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [onStatusChange]);

  const isBooting =
    preview !== null &&
    (preview.running ||
      ["preparing", "building_test_image", "booting"].includes(preview.status)) &&
    preview.status !== "ready" &&
    preview.status !== "error";

  const showLogs = showLogsOverride !== null ? showLogsOverride : isBooting;

  useEffect(() => {
    const buildId = preview?.build_id ?? null;
    const startedFreshBoot = isBooting && !prevBootingRef.current;
    const switchedBuild =
      Boolean(buildId) && prevBuildIdRef.current !== null && buildId !== prevBuildIdRef.current;

    if (startedFreshBoot || switchedBuild) {
      setShowLogsOverride(null);
    }

    prevBootingRef.current = isBooting;
    if (buildId) {
      prevBuildIdRef.current = buildId;
    }
  }, [isBooting, preview?.build_id]);

  useEffect(() => {
    if (showLogs && isBooting && logContainerRef.current) {
      logContainerRef.current.scrollTop = logContainerRef.current.scrollHeight;
    }
  }, [preview?.log_tail, showLogs, isBooting]);

  if (!preview || (!preview.running && (preview.status === "stopped" || preview.status === "offline"))) {
    return null;
  }

  const isReady = preview.status === "ready";
  const isError = preview.status === "error";
  const progressPct = isReady
    ? 100
    : typeof preview.progress_pct === "number"
      ? preview.progress_pct
      : preview.status === "building_test_image"
        ? 20
        : preview.status === "booting"
          ? 40
          : 10;

  async function handleStop() {
    setStopping(true);
    try {
      const stopped = await stopQemuPreview();
      setPreview(stopped);
      onStatusChange?.(stopped);
    } catch {
      // Ignore transient stop error; next poll updates status
    } finally {
      setStopping(false);
    }
  }

  return (
    <div
      className={`space-y-3 rounded-xl border p-4 ${
        isReady
          ? "border-emerald-500/40 bg-emerald-950/20"
          : isError
            ? "border-rose-500/40 bg-rose-950/20"
            : "border-indigo-500/40 bg-indigo-950/20"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          {isReady ? (
            <Globe className="h-5 w-5 text-emerald-400" />
          ) : isError ? (
            <XCircle className="h-5 w-5 text-rose-400" />
          ) : (
            <Loader2 className="h-5 w-5 animate-spin text-indigo-400" />
          )}
          <div>
            <div className="text-sm font-semibold text-slate-100">
              {isReady
                ? "Emulated OpenWrt Router Web UI (LuCI) is Live"
                : isError
                  ? "Emulated Router Preview Failed"
                  : preview.stage === "configuring_luci"
                    ? "Configuring LuCI & Firewall on Emulated Router..."
                    : preview.stage === "kernel_boot"
                      ? "Booting OpenWrt Linux Kernel in QEMU..."
                      : preview.status === "building_test_image"
                        ? "Building Generic Shadow Image for Router Web UI..."
                        : "Starting Emulated OpenWrt OS in QEMU..."}
            </div>
            <div className="font-mono text-[11px] text-slate-400">
              {preview.build_id ? `Build ${preview.build_id.slice(0, 8)} • ` : ""}
              Stage: {preview.stage || preview.status} ({progressPct}%) • Endpoint: {preview.webui_url}
              {preview.boot_duration_sec ? ` • Booted in ${preview.boot_duration_sec}s` : ""}
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {isReady && (
            <>
              <a
                href={preview.webui_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-1.5 text-xs font-semibold text-white shadow-sm hover:bg-emerald-500"
              >
                <ExternalLink className="h-3.5 w-3.5" />
                Open Router Web UI
              </a>
              <button
                type="button"
                onClick={() => {
                  void copyToClipboard(preview.webui_url);
                }}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
              >
                <Copy className="h-3.5 w-3.5" />
                Copy URL
              </button>
            </>
          )}

          {preview.log_tail && (
            <button
              type="button"
              onClick={() => setShowLogsOverride(!showLogs)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
            >
              <Terminal className="h-3.5 w-3.5" />
              {showLogs ? "Hide Boot Log" : "Boot Log"}
            </button>
          )}

          {(isReady || isBooting || isError) && (
            <button
              type="button"
              disabled={stopping}
              onClick={handleStop}
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/15 px-3 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-500/25 disabled:opacity-50"
            >
              <Square className="h-3 w-3" />
              {stopping ? "Stopping..." : "Stop Router"}
            </button>
          )}
        </div>
      </div>

      {/* Animated Bring-Up Progress Bar & Stage Pills */}
      {!isError && (
        <div className="space-y-2">
          <div className="h-2 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className={`h-full rounded-full transition-all duration-500 ${
                isReady
                  ? "bg-emerald-500"
                  : "bg-gradient-to-r from-indigo-500 via-sky-400 to-indigo-400"
              }`}
              style={{ width: `${Math.max(8, Math.min(100, progressPct))}%` }}
            />
          </div>
          <div className="grid grid-cols-2 gap-1.5 md:grid-cols-4">
            {PREVIEW_STAGES.map((st, idx) => {
              const nextMin = PREVIEW_STAGES[idx + 1]?.minPct ?? 101;
              const done = isReady || progressPct >= nextMin;
              const current = !isReady && progressPct >= st.minPct && progressPct < nextMin;
              return (
                <div
                  key={st.key}
                  className={`rounded-md border px-2 py-1 text-[11px] font-medium ${
                    done
                      ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                      : current
                        ? "border-indigo-500/50 bg-indigo-500/15 text-indigo-200"
                        : "border-slate-800 bg-slate-950/50 text-slate-500"
                  }`}
                >
                  {st.label}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {preview.error && (
        <div className="whitespace-pre-wrap break-words rounded-lg border border-rose-500/30 bg-rose-950/40 px-3 py-2 font-mono text-xs text-rose-300">
          {preview.error}
        </div>
      )}

      {showLogs && preview.log_tail && (
        <pre
          ref={logContainerRef}
          className="max-h-44 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-slate-800 bg-black p-2.5 font-mono text-[11px] text-emerald-300"
        >
          {preview.log_tail}
        </pre>
      )}
    </div>
  );
}
