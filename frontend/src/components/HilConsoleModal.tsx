import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Copy,
  Cpu,
  Download,
  Loader2,
  MinusCircle,
  Power,
  Square,
  Terminal,
  X,
  XCircle,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { getHilRun, getHilUartLog, hilWsUrl, stopHilRun } from "../api/client";
import type { HilRun, QemuCheckItem } from "../types/forge";
import { copyToClipboard } from "../utils/clipboard";

interface Props {
  runId: string | null;
  benchName?: string;
  onClose: () => void;
  onRunUpdated?: () => void;
}

const ORDERED_HIL_CHECKS: { key: string; label: string }[] = [
  { key: "uboot_tftp_boot", label: "1. Bootloader Interrupt & TFTP RAM Boot" },
  { key: "flash_nand_mtd", label: "2. Flash / Storage Read-Only Check" },
  { key: "uci_defaults", label: "3. UCI Defaults Execution" },
  { key: "package_audit", label: "4. Package Manifest Audit" },
  { key: "service_state", label: "5. Role Service State" },
  { key: "wifi_radios", label: "6. Wireless Radio Hardware" },
  { key: "dsa_network", label: "7. Network & Switch Interfaces" },
  { key: "luci_http", label: "8. LuCI Web UI HTTP Probe" },
  { key: "adoption_check", label: "9. Fleet Adoption Probe" },
];

// eslint-disable-next-line no-control-regex
const ANSI_RE = /\x1b\[[0-9;?]*[a-zA-Z]/g;
// eslint-disable-next-line no-control-regex
const NUL_RE = /\x00/g;

function stripAnsi(text: string): string {
  return text.replace(ANSI_RE, "").replace(NUL_RE, "");
}

function isCheckItem(val: unknown): val is QemuCheckItem {
  return (
    typeof val === "object" &&
    val !== null &&
    "passed" in val &&
    typeof (val as QemuCheckItem).passed === "boolean"
  );
}

export function HilConsoleModal({ runId, benchName, onClose, onRunUpdated }: Props) {
  const [run, setRun] = useState<HilRun | null>(null);
  const [uartLines, setUartLines] = useState<string[]>([]);
  const [checks, setChecks] = useState<Record<string, QemuCheckItem>>({});
  const [flashChip, setFlashChip] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [copied, setCopied] = useState(false);
  const preRef = useRef<HTMLPreElement | null>(null);

  const status = run?.status ?? "queued";
  const isTerminal = ["passed", "failed", "timed_out", "stopped"].includes(status);

  useEffect(() => {
    if (!runId) return;
    setUartLines([]);
    setChecks({});
    setFlashChip(null);
    setStatusMessage(null);
    setErrorBanner(null);

    getHilRun(runId)
      .then((r) => {
        setRun(r);
        const parsed: Record<string, QemuCheckItem> = {};
        for (const [k, v] of Object.entries(r.checks_json ?? {})) {
          if (isCheckItem(v)) parsed[k] = v;
        }
        setChecks(parsed);
        if (typeof r.checks_json?._error === "string") {
          setErrorBanner(r.checks_json._error);
        }
      })
      .catch(() => {});

    getHilUartLog(runId)
      .then((res) => {
        if (res.uart) setUartLines(stripAnsi(res.uart).split("\n"));
      })
      .catch(() => {});

    const ws = new WebSocket(hilWsUrl(runId));
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data) as Record<string, unknown>;
        if (msg.type === "snapshot") {
          if (typeof msg.uart === "string" && msg.uart) {
            setUartLines(stripAnsi(msg.uart).split("\n"));
          }
          if (typeof msg.detected_flash_chip === "string" && msg.detected_flash_chip) {
            setFlashChip(msg.detected_flash_chip);
          }
          if (msg.checks && typeof msg.checks === "object") {
            const parsed: Record<string, QemuCheckItem> = {};
            for (const [k, v] of Object.entries(msg.checks as Record<string, unknown>)) {
              if (isCheckItem(v)) parsed[k] = v;
            }
            setChecks(parsed);
          }
          if (typeof msg.status === "string") {
            setRun((prev) => (prev ? { ...prev, status: msg.status as string } : prev));
          }
        } else if (msg.type === "uart" && typeof msg.line === "string") {
          setUartLines((prev) => [...prev.slice(-1500), stripAnsi(msg.line as string)]);
        } else if (msg.type === "status") {
          if (typeof msg.status === "string") {
            setRun((prev) => (prev ? { ...prev, status: msg.status as string } : prev));
          }
          if (typeof msg.message === "string") setStatusMessage(msg.message);
        } else if (msg.type === "flash_chip" && typeof msg.detected_flash_chip === "string") {
          setFlashChip(msg.detected_flash_chip);
        } else if (msg.type === "check" && typeof msg.key === "string" && isCheckItem(msg.check)) {
          setChecks((prev) => ({ ...prev, [msg.key as string]: msg.check as QemuCheckItem }));
        } else if (msg.type === "completed" || msg.type === "failed") {
          if (typeof msg.status === "string") {
            setRun((prev) =>
              prev
                ? {
                    ...prev,
                    status: msg.status as string,
                    boot_duration_sec:
                      typeof msg.boot_duration_sec === "number"
                        ? msg.boot_duration_sec
                        : prev.boot_duration_sec,
                  }
                : prev
            );
          }
          if (typeof msg.error === "string") setErrorBanner(msg.error);
          onRunUpdated?.();
        }
      } catch {
        // ignore malformed websocket event
      }
    };
    return () => ws.close();
  }, [runId, onRunUpdated]);

  useEffect(() => {
    if (preRef.current) {
      preRef.current.scrollTop = preRef.current.scrollHeight;
    }
  }, [uartLines]);

  if (!runId) return null;

  async function handleStop() {
    if (!runId || stopping || isTerminal) return;
    setStopping(true);
    try {
      const updated = await stopHilRun(runId);
      setRun(updated);
      onRunUpdated?.();
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to stop HIL run.");
    } finally {
      setStopping(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm">
      <div className="flex max-h-[90vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border border-slate-800 bg-slate-950 shadow-2xl">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-slate-900/80 px-5 py-3.5">
          <div className="flex flex-wrap items-center gap-2.5">
            <Cpu className="h-4 w-4 text-indigo-400" />
            <span className="text-sm font-semibold text-slate-100">
              UART / TFTP HIL Run {benchName ? `— ${benchName}` : ""}
            </span>
            <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
              {run?.shadow_profile_used ?? "..."} • RAM-only initramfs
            </span>
            <span
              className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                status === "passed"
                  ? "bg-emerald-500/20 text-emerald-300"
                  : status === "failed" || status === "timed_out"
                    ? "bg-rose-500/20 text-rose-300"
                    : status === "awaiting_power_cycle"
                      ? "bg-amber-500/20 text-amber-300"
                      : "bg-indigo-500/20 text-indigo-300"
              }`}
            >
              {!isTerminal && <Loader2 className="h-3 w-3 animate-spin" />}
              {status}
            </span>
            {flashChip && (
              <span className="rounded bg-cyan-500/15 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                Storage: {flashChip}
              </span>
            )}
            {run?.boot_duration_sec != null && (
              <span className="inline-flex items-center gap-1 text-[11px] text-slate-400">
                <Clock className="h-3 w-3" />
                {run.boot_duration_sec.toFixed(1)}s
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            {!isTerminal && (
              <button
                type="button"
                onClick={handleStop}
                disabled={stopping}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-900/50 disabled:opacity-50"
              >
                <Square className="h-3 w-3" />
                Stop Run
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              aria-label="Close HIL console"
              className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          {status === "awaiting_power_cycle" && (
            <div className="flex items-start gap-3 rounded-xl border border-amber-500/50 bg-amber-950/40 px-4 py-3 text-xs text-amber-200">
              <Power className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
              <div>
                <div className="font-semibold text-amber-100">Action Required: Power-Cycle the Router Now</div>
                <p className="mt-0.5">
                  {statusMessage ??
                    "Unplug and replug power on the Cudy WR3000S v1. hil-bridge is listening on UART at 115200 8N1 and will automatically interrupt U-Boot and load the RAM-only initramfs image via TFTP."}
                </p>
              </div>
            </div>
          )}

          {errorBanner && (
            <div className="flex items-start gap-2.5 rounded-xl border border-rose-500/40 bg-rose-950/40 px-4 py-3 text-xs text-rose-200">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
              <span>{errorBanner}</span>
            </div>
          )}

          {/* 9-Point Verification Grid */}
          <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
            {ORDERED_HIL_CHECKS.map((item) => {
              const chk = checks[item.key];
              return (
                <div
                  key={item.key}
                  className={`rounded-xl border p-3 text-xs ${
                    !chk
                      ? "border-slate-800 bg-slate-900/40 text-slate-400"
                      : chk.skipped
                        ? "border-slate-700/80 bg-slate-900/60 text-slate-300"
                        : chk.passed
                          ? "border-emerald-500/35 bg-emerald-950/20 text-emerald-100"
                          : "border-rose-500/40 bg-rose-950/25 text-rose-100"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2 font-medium">
                    <span>{item.label}</span>
                    {!chk ? (
                      <Clock className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                    ) : chk.skipped ? (
                      <MinusCircle className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                    ) : chk.passed ? (
                      <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                    ) : (
                      <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                    )}
                  </div>
                  <p className="mt-1 text-[11px] leading-relaxed text-slate-400">
                    {chk?.detail ?? "Waiting..."}
                  </p>
                </div>
              );
            })}
          </div>

          {/* Live UART Transcript */}
          <div className="rounded-xl border border-slate-800 bg-black/80">
            <div className="flex items-center justify-between border-b border-slate-800 px-3.5 py-2 text-xs">
              <span className="inline-flex items-center gap-1.5 font-mono text-slate-300">
                <Terminal className="h-3.5 w-3.5 text-indigo-400" />
                Live 3.3V UART Console ({uartLines.length} lines)
              </span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={uartLines.length === 0}
                  onClick={async () => {
                    const ok = await copyToClipboard(uartLines.join("\n"));
                    if (ok) {
                      setCopied(true);
                      window.setTimeout(() => setCopied(false), 1800);
                    } else {
                      setErrorBanner("Browser blocked clipboard copy — use Download Log instead.");
                    }
                  }}
                  className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-300 hover:bg-slate-800 disabled:opacity-40"
                >
                  <Copy className="h-3 w-3" />
                  {copied ? "Copied!" : "Copy Log"}
                </button>
                <button
                  type="button"
                  disabled={uartLines.length === 0}
                  onClick={async () => {
                    let fullText = uartLines.join("\n");
                    if (runId) {
                      try {
                        const res = await getHilUartLog(runId);
                        if (res.uart && res.uart.length > fullText.length) {
                          fullText = stripAnsi(res.uart);
                        }
                      } catch {
                        // Fall back to currently streamed lines
                      }
                    }
                    const profileSlug = (run?.shadow_profile_used ?? "dut").replace(/[^A-Za-z0-9._-]+/g, "_");
                    const runShort = (runId ?? "run").slice(0, 8);
                    const blob = new Blob([fullText + "\n"], { type: "text/plain;charset=utf-8" });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement("a");
                    a.href = url;
                    a.download = `hil-uart-${profileSlug}-${runShort}.log`;
                    document.body.appendChild(a);
                    a.click();
                    document.body.removeChild(a);
                    URL.revokeObjectURL(url);
                  }}
                  className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-300 hover:bg-slate-800 disabled:opacity-40"
                >
                  <Download className="h-3 w-3" />
                  Download Log
                </button>
              </div>
            </div>
            <pre
              ref={preRef}
              className="max-h-80 overflow-auto p-3.5 font-mono text-[11px] leading-relaxed text-emerald-300/90"
            >
              {uartLines.length > 0
                ? uartLines.join("\n")
                : "Waiting for UART output from hil-bridge..."}
            </pre>
          </div>
        </div>
      </div>
    </div>
  );
}
