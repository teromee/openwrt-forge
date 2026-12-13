import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Copy,
  Cpu,
  Globe,
  Loader2,
  MinusCircle,
  RotateCcw,
  Square,
  Terminal,
  X,
  XCircle,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  getQemuConsole,
  getQemuPreviewStatus,
  getQemuRun,
  qemuWsUrl,
  startQemuPreview,
  startQemuVerify,
  stopQemuPreview,
  stopQemuRun,
} from "../api/client";
import type { QemuCheckItem, QemuPreviewStatus, QemuRun } from "../types/forge";
import { copyToClipboard } from "../utils/clipboard";
import { QemuPreviewBanner } from "./QemuPreviewBanner";

interface Props {
  runId: string | null;
  buildId?: string | null;
  onRunStarted?: (newRunId: string) => void;
  onClose: () => void;
}

const ORDERED_CHECKS: { key: string; label: string }[] = [
  { key: "kernel_boot", label: "1. Kernel & Rootfs Boot" },
  { key: "procd_ready", label: "2. procd Init Complete" },
  { key: "uci_defaults", label: "3. UCI Defaults Execution" },
  { key: "package_audit", label: "4. Package Manifest Audit" },
  { key: "service_state", label: "5. Role Service State" },
  { key: "loopback_adoption", label: "6. Loopback Adoption Test" },
];

// eslint-disable-next-line no-control-regex
const ANSI_RE = /\x1b\[[0-9;?]*[a-zA-Z]/g;

function stripAnsi(text: string): string {
  return text.replace(ANSI_RE, "");
}

function isCheckItem(val: unknown): val is QemuCheckItem {
  return (
    typeof val === "object" &&
    val !== null &&
    "passed" in val &&
    typeof (val as QemuCheckItem).passed === "boolean"
  );
}

export function QemuConsoleModal({ runId, buildId, onRunStarted, onClose }: Props) {
  const [run, setRun] = useState<QemuRun | null>(null);
  const [consoleLines, setConsoleLines] = useState<string[]>([]);
  const [checks, setChecks] = useState<Record<string, QemuCheckItem>>({});
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [restarting, setRestarting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [launchingUi, setLaunchingUi] = useState(false);
  const [consoleOpen, setConsoleOpen] = useState(true);
  const [previewStatus, setPreviewStatus] = useState<QemuPreviewStatus | null>(null);
  const consolePreRef = useRef<HTMLPreElement | null>(null);

  const effectiveBuildId = buildId ?? run?.build_id ?? null;
  const status = run?.status ?? "queued";
  const isTerminal = ["passed", "failed", "timed_out", "stopped"].includes(status);
  const isPreviewActive = Boolean(
    previewStatus &&
      (previewStatus.running ||
        ["preparing", "building_test_image", "booting", "ready"].includes(previewStatus.status)) &&
      !["stopped", "offline", "error"].includes(previewStatus.status)
  );
  const canStopQemu = !isTerminal || isPreviewActive;

  async function handleStopQemu() {
    if (!runId || stopping || !canStopQemu) return;
    setStopping(true);
    setErrorBanner(null);
    try {
      if (!isTerminal) {
        const stoppedRun = await stopQemuRun(runId);
        setRun(stoppedRun);
      }
      if (isPreviewActive) {
        const stoppedPreview = await stopQemuPreview();
        setPreviewStatus(stoppedPreview);
      }
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to stop QEMU");
    } finally {
      setStopping(false);
    }
  }

  async function handleLaunchWebUi() {
    if (!effectiveBuildId || launchingUi) return;
    setLaunchingUi(true);
    try {
      const st = await startQemuPreview(effectiveBuildId);
      setPreviewStatus(st);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to launch emulated Router Web UI");
    } finally {
      setLaunchingUi(false);
    }
  }

  async function handleRerun() {
    if (!effectiveBuildId || restarting) return;
    setRestarting(true);
    setErrorBanner(null);
    try {
      const fresh = await startQemuVerify(effectiveBuildId);
      setRun(fresh);
      setConsoleLines([]);
      setChecks({});
      onRunStarted?.(fresh.id);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to restart QEMU test");
    } finally {
      setRestarting(false);
    }
  }

  useEffect(() => {
    if (!runId) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [runId, onClose]);

  useEffect(() => {
    if (consoleOpen && !isTerminal && consolePreRef.current) {
      consolePreRef.current.scrollTop = consolePreRef.current.scrollHeight;
    }
  }, [consoleLines, consoleOpen, isTerminal]);

  useEffect(() => {
    if (!runId) return;
    let cancelled = false;
    setConsoleLines([]);
    setChecks({});
    setErrorBanner(null);

    getQemuPreviewStatus()
      .then((st) => {
        if (!cancelled && st.status !== "stopped" && st.status !== "offline") {
          setPreviewStatus(st);
        }
      })
      .catch(() => {});

    getQemuRun(runId)
      .then((initial) => {
        if (cancelled) return;
        setRun(initial);
        const parsed: Record<string, QemuCheckItem> = {};
        for (const [k, v] of Object.entries(initial.checks_json ?? {})) {
          if (isCheckItem(v)) parsed[k] = v;
        }
        setChecks(parsed);
        if (typeof initial.checks_json?.error === "string") {
          setErrorBanner(initial.checks_json.error);
        }
      })
      .catch(() => {});

    getQemuConsole(runId)
      .then((res) => {
        if (!cancelled && res.console) {
          setConsoleLines(res.console.split("\n"));
        }
      })
      .catch(() => {});

    const ws = new WebSocket(qemuWsUrl(runId));
    ws.onmessage = (evt) => {
      if (cancelled) return;
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "snapshot") {
          if (typeof msg.console === "string" && msg.console) {
            setConsoleLines(msg.console.split("\n"));
          }
          if (msg.checks && typeof msg.checks === "object") {
            const next: Record<string, QemuCheckItem> = {};
            for (const [k, v] of Object.entries(msg.checks)) {
              if (isCheckItem(v)) next[k] = v;
            }
            setChecks(next);
            if (typeof msg.checks.error === "string") setErrorBanner(msg.checks.error);
          }
        } else if (msg.type === "console" && typeof msg.line === "string") {
          setConsoleLines((prev) => [...prev.slice(-800), msg.line]);
        } else if (msg.type === "status" && msg.status) {
          setRun((prev) => (prev ? { ...prev, status: msg.status } : prev));
        } else if (msg.type === "check" && msg.key) {
          setChecks((prev) => ({
            ...prev,
            [msg.key]: {
              label: msg.label ?? msg.key,
              passed: Boolean(msg.passed),
              skipped: Boolean(msg.skipped),
              detail: String(msg.detail ?? ""),
            },
          }));
        } else if (msg.type === "completed") {
          setRun((prev) =>
            prev
              ? {
                  ...prev,
                  status: msg.status ?? prev.status,
                  boot_duration_sec: msg.boot_duration_sec ?? prev.boot_duration_sec,
                }
              : prev
          );
          if (msg.checks && typeof msg.checks === "object") {
            const next: Record<string, QemuCheckItem> = {};
            for (const [k, v] of Object.entries(msg.checks)) {
              if (isCheckItem(v)) next[k] = v;
            }
            setChecks(next);
            if (typeof msg.checks.error === "string") setErrorBanner(msg.checks.error);
          }
        }
      } catch {
        // ignore malformed event
      }
    };

    const poll = window.setInterval(() => {
      getQemuRun(runId)
        .then((fresh) => {
          if (cancelled) return;
          setRun(fresh);
          const next: Record<string, QemuCheckItem> = {};
          for (const [k, v] of Object.entries(fresh.checks_json ?? {})) {
            if (isCheckItem(v)) next[k] = v;
          }
          if (Object.keys(next).length > 0) setChecks(next);
          if (typeof fresh.checks_json?.error === "string") {
            setErrorBanner(fresh.checks_json.error);
          }
          if (["passed", "failed", "timed_out", "stopped"].includes(fresh.status)) {
            window.clearInterval(poll);
          }
        })
        .catch(() => {});
    }, 2500);

    return () => {
      cancelled = true;
      window.clearInterval(poll);
      ws.close();
    };
  }, [runId]);

  if (!runId) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        className="flex max-h-[90vh] w-full max-w-4xl flex-col rounded-2xl border border-slate-700 bg-slate-900 p-5 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-3 border-b border-slate-800 pb-3">
          <div className="flex min-w-0 items-center gap-2.5">
            <Terminal className="h-5 w-5 shrink-0 text-indigo-400" />
            <div className="min-w-0">
              <h3 className="truncate text-base font-semibold text-slate-100">
                QEMU Generic Boot Verification
              </h3>
              <p className="truncate font-mono text-[11px] text-slate-400">
                Run {runId.slice(0, 8)} • Target: {run?.qemu_target ?? "x86/64"}
                {run?.boot_duration_sec ? ` • Booted in ${run.boot_duration_sec}s` : ""}
              </p>
            </div>
          </div>

          <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
            {effectiveBuildId && (
              <>
                <button
                  type="button"
                  disabled={launchingUi}
                  onClick={handleLaunchWebUi}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 text-xs font-medium text-sky-200 hover:bg-sky-500/25 disabled:opacity-50"
                >
                  <Globe className="h-3.5 w-3.5" />
                  {launchingUi ? "Launching UI..." : "Launch Router UI"}
                </button>
                <button
                  type="button"
                  disabled={restarting}
                  onClick={handleRerun}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1 text-xs font-medium text-indigo-200 hover:bg-indigo-500/25 disabled:opacity-50"
                >
                  <RotateCcw className={`h-3.5 w-3.5 ${restarting ? "animate-spin" : ""}`} />
                  {restarting ? "Restarting..." : "Re-run QEMU"}
                </button>
              </>
            )}
            <button
              type="button"
              disabled={stopping || !canStopQemu}
              onClick={handleStopQemu}
              title={
                canStopQemu
                  ? "Stop the running QEMU virtual machine"
                  : "QEMU VM is already stopped"
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/15 px-2.5 py-1 text-xs font-medium text-rose-200 hover:bg-rose-500/25 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Square className="h-3 w-3" />
              {stopping ? "Stopping..." : "Stop QEMU"}
            </button>
            {status === "passed" ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/20 px-3 py-1 text-xs font-semibold text-emerald-300">
                <CheckCircle2 className="h-3.5 w-3.5" /> QEMU Passed
              </span>
            ) : status === "stopped" ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/20 px-3 py-1 text-xs font-semibold text-amber-300">
                <Square className="h-3 w-3" /> Stopped
              </span>
            ) : status === "failed" || status === "timed_out" ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-rose-500/20 px-3 py-1 text-xs font-semibold text-rose-300">
                <XCircle className="h-3.5 w-3.5" /> {status}
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 rounded-full bg-indigo-500/20 px-3 py-1 text-xs font-semibold text-indigo-300">
                <Loader2 className="h-3.5 w-3.5 animate-spin" /> {status}
              </span>
            )}
            <button
              type="button"
              onClick={onClose}
              aria-label="Close QEMU console"
              className="shrink-0 rounded-lg p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Filtered Hardware Packages */}
        {run && run.filtered_hw_packages_json.length > 0 && (
          <div className="mt-3 flex flex-wrap items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-[11px]">
            <Cpu className="h-3.5 w-3.5 text-amber-400" />
            <span className="text-slate-400">Hardware-only packages excluded from generic shadow VM:</span>
            {run.filtered_hw_packages_json.map((pkg) => (
              <span key={pkg} className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-amber-200">
                {pkg}
              </span>
            ))}
          </div>
        )}

        {errorBanner && (
          <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 font-mono text-xs text-rose-300">
            {errorBanner}
          </div>
        )}

        {previewStatus && previewStatus.status !== "stopped" && (
          <div className="mt-3">
            <QemuPreviewBanner externalStatus={previewStatus} onStatusChange={setPreviewStatus} />
          </div>
        )}

        {/* 6-Point Checklist */}
        <div className="mt-4 grid gap-2 md:grid-cols-2 lg:grid-cols-3">
          {ORDERED_CHECKS.map((item) => {
            const result = checks[item.key];
            const isAdoptionInactive =
              Boolean(result?.skipped) ||
              (item.key === "loopback_adoption" && run?.checks_json?.run_adoption_check === false);
            return (
              <div
                key={item.key}
                className={`rounded-lg border p-2.5 text-xs ${
                  isAdoptionInactive
                    ? "border-slate-700/70 bg-slate-900/40 opacity-75"
                    : result?.passed
                      ? "border-emerald-500/40 bg-emerald-950/20"
                      : result && !result.passed
                        ? "border-rose-500/40 bg-rose-950/20"
                        : "border-slate-800 bg-slate-950/50"
                }`}
              >
                <div className="flex items-center gap-1.5 font-semibold text-slate-100">
                  {isAdoptionInactive ? (
                    <MinusCircle className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                  ) : result?.passed ? (
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  ) : result && !result.passed ? (
                    <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                  ) : isTerminal ? (
                    <Clock className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                  ) : (
                    <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-indigo-400" />
                  )}
                  <span className={`truncate ${isAdoptionInactive ? "text-slate-400" : ""}`}>
                    {item.label}
                  </span>
                  {isAdoptionInactive && (
                    <span className="ml-auto rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-slate-400">
                      Inactive
                    </span>
                  )}
                </div>
                <p className="mt-1 text-[11px] text-slate-400">
                  {isAdoptionInactive
                    ? result?.detail || "Inactive — Fleet Adoption was not selected for this build."
                    : result?.detail || (isTerminal ? "Not reached" : "Waiting...")}
                </p>
              </div>
            );
          })}
        </div>

        {/* Live Serial Console */}
        <div className={`mt-4 flex flex-col ${consoleOpen ? "min-h-0 flex-1" : ""}`}>
          <div className="mb-1.5 flex items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-slate-950/60 px-3 py-1.5 text-xs">
            <div className="flex items-center gap-2">
              <span className="font-semibold text-slate-300">Live Serial Console (`ttyS0`)</span>
              <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                {consoleLines.length} lines
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => {
                  void copyToClipboard(consoleLines.join("\n"));
                }}
                className="inline-flex items-center gap-1 rounded bg-slate-800 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-700"
              >
                <Copy className="h-3 w-3" /> Copy Log
              </button>
              <button
                type="button"
                onClick={() => setConsoleOpen((open) => !open)}
                className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-800"
              >
                {consoleOpen ? (
                  <>
                    <ChevronDown className="h-3 w-3" /> Minimize
                  </>
                ) : (
                  <>
                    <ChevronUp className="h-3 w-3" /> Open Console
                  </>
                )}
              </button>
            </div>
          </div>
          {consoleOpen && (
            <pre
              ref={consolePreRef}
              className="min-h-[200px] flex-1 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-slate-800 bg-black p-3 font-mono text-[11px] leading-relaxed text-emerald-300"
            >
              {consoleLines.length > 0
                ? stripAnsi(consoleLines.join("\n"))
                : "[qemu-runner] Waiting for shadow image build and serial boot output..."}
            </pre>
          )}
        </div>
      </div>
    </div>
  );
}
