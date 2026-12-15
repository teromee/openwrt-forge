import { AlertTriangle, CheckCircle2, HardDrive, MinusCircle, PlusCircle, ShieldAlert } from "lucide-react";
import type { PackageResolveResponse } from "../types/forge";

interface Props {
  resolution: PackageResolveResponse | null;
  loading: boolean;
  onResolveHardConflict?: (keepPkg: string, removePkg: string) => void;
}

export function ConflictDiffPanel({ resolution, loading, onResolveHardConflict }: Props) {
  if (loading && !resolution) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5 text-sm text-slate-400">
        Resolving OpenWrt package dependencies &amp; conflicts...
      </div>
    );
  }

  if (!resolution) {
    return null;
  }

  const flashPct = resolution.flash_estimate.device_flash_mb
    ? Math.min(
        100,
        Math.max(
          5,
          Math.round(
            ((Math.max(0, resolution.flash_estimate.net_delta_kb) + 4096) /
              (resolution.flash_estimate.device_flash_mb * 1024)) *
              100
          )
        )
      )
    : null;

  return (
    <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/70 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
        <div>
          <h3 className="text-sm font-semibold text-slate-100">
            Live Package &amp; Conflict Resolution Plan
          </h3>
          <p className="text-xs text-slate-400">
            Package manager:{" "}
            <span className="rounded bg-indigo-500/20 px-1.5 py-0.5 font-mono text-indigo-300">
              {resolution.package_manager}
            </span>{" "}
            ({resolution.openwrt_version})
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px]">
            <span
              className={`rounded-full px-2 py-0.5 font-semibold ${
                resolution.resolution_source === "versioned_index"
                  ? "bg-emerald-500/20 text-emerald-300"
                  : "bg-amber-500/20 text-amber-300"
              }`}
            >
              {resolution.resolution_source === "versioned_index"
                ? "Versioned Index"
                : "Built-in Rules Estimate"}
            </span>
            {resolution.resolution_note && (
              <span className="text-slate-400">{resolution.resolution_note}</span>
            )}
          </div>
        </div>
        {resolution.can_build ? (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-500/15 px-3 py-1 text-xs font-medium text-emerald-300">
            <CheckCircle2 className="h-3.5 w-3.5" />
            Ready to Build
          </span>
        ) : (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-rose-500/20 px-3 py-1 text-xs font-medium text-rose-300">
            <ShieldAlert className="h-3.5 w-3.5" />
            {resolution.hard_conflicts.length} Hard Conflict(s)
          </span>
        )}
      </div>

      {/* Hard Conflicts (Blocking) */}
      {resolution.hard_conflicts.length > 0 && (
        <div className="space-y-2 rounded-lg border border-rose-500/40 bg-rose-950/30 p-3.5">
          <div className="flex items-center gap-2 text-xs font-semibold text-rose-300">
            <ShieldAlert className="h-4 w-4" />
            Action Required: Mutually Exclusive Packages Selected
          </div>
          {resolution.hard_conflicts.map((hc) => (
            <div
              key={`${hc.package_a}-${hc.package_b}`}
              className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-slate-950/60 p-2.5 text-xs"
            >
              <div>
                <span className="font-mono text-rose-200">{hc.package_a}</span>{" "}
                <span className="text-slate-400">vs</span>{" "}
                <span className="font-mono text-rose-200">{hc.package_b}</span>
                <p className="mt-0.5 text-slate-400">{hc.reason}</p>
              </div>
              {onResolveHardConflict && (
                <div className="flex gap-2">
                  {hc.package_b.startsWith("-") && hc.options.length >= 2 ? (
                    <>
                      <button
                        type="button"
                        onClick={() => onResolveHardConflict(hc.options[0], hc.package_a)}
                        className="rounded bg-indigo-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-indigo-500"
                      >
                        {hc.options[0]}
                      </button>
                      <button
                        type="button"
                        onClick={() => onResolveHardConflict(hc.options[1], hc.package_b)}
                        className="rounded bg-slate-700 px-2.5 py-1 text-xs font-medium text-slate-100 hover:bg-slate-600"
                      >
                        {hc.options[1]}
                      </button>
                    </>
                  ) : (
                    <>
                      <button
                        type="button"
                        onClick={() => onResolveHardConflict(hc.package_a, hc.package_b)}
                        className="rounded bg-indigo-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-indigo-500"
                      >
                        Keep {hc.package_a}
                      </button>
                      <button
                        type="button"
                        onClick={() => onResolveHardConflict(hc.package_b, hc.package_a)}
                        className="rounded bg-slate-700 px-2.5 py-1 text-xs font-medium text-slate-100 hover:bg-slate-600"
                      >
                        Keep {hc.package_b}
                      </button>
                    </>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {/* 3-Bucket Grid */}
      <div className="grid gap-3 md:grid-cols-3">
        {/* Bucket 1: Staying / Keeping */}
        <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
          <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-emerald-300">
            <CheckCircle2 className="h-3.5 w-3.5" />
            Staying / Keeping ({resolution.keeping.length})
          </div>
          <div className="flex flex-wrap gap-1.5">
            {resolution.keeping.map((pkg) => (
              <span
                key={pkg}
                className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300"
              >
                {pkg}
              </span>
            ))}
          </div>
        </div>

        {/* Bucket 2: Adding */}
        <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
          <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-sky-300">
            <PlusCircle className="h-3.5 w-3.5" />
            Adding ({resolution.adding.length + resolution.auto_dependencies.length})
          </div>
          <div className="flex flex-wrap gap-1.5">
            {resolution.adding.map((pkg) => (
              <span
                key={pkg}
                className="rounded bg-sky-500/20 px-2 py-0.5 font-mono text-[11px] text-sky-200"
              >
                +{pkg}
              </span>
            ))}
            {resolution.auto_dependencies.map((pkg) => (
              <span
                key={pkg}
                className="rounded bg-sky-900/40 px-2 py-0.5 font-mono text-[11px] text-sky-300"
              >
                +{pkg} (dep)
              </span>
            ))}
            {resolution.adding.length === 0 && (
              <span className="text-xs text-slate-500">No extra packages added.</span>
            )}
          </div>
        </div>

        {/* Bucket 3: Removing due to Conflict */}
        <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
          <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-amber-300">
            <MinusCircle className="h-3.5 w-3.5" />
            Removed ({resolution.removing_due_to_conflict.length + resolution.explicitly_removed.length})
          </div>
          <div className="space-y-1.5">
            {resolution.removing_due_to_conflict.map((rem) => (
              <div
                key={rem.removed_package}
                className="rounded border border-amber-500/30 bg-amber-950/30 p-2 text-[11px]"
              >
                <div className="font-mono font-medium text-amber-200">
                  -{rem.removed_package}
                </div>
                <div className="mt-0.5 text-amber-300/80">{rem.reason}</div>
              </div>
            ))}
            {resolution.explicitly_removed.map((pkg) => (
              <span
                key={pkg}
                className="inline-block rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-amber-300"
              >
                -{pkg} (manual)
              </span>
            ))}
            {resolution.removing_due_to_conflict.length === 0 &&
              resolution.explicitly_removed.length === 0 && (
                <span className="text-xs text-slate-500">No conflicts or removals.</span>
              )}
          </div>
        </div>
      </div>

      {/* Flash Estimate & Warnings */}
      <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="inline-flex items-center gap-1.5 font-medium text-slate-300">
            <HardDrive className="h-3.5 w-3.5 text-indigo-400" />
            Estimated Flash Delta:{" "}
            <span className="font-mono text-slate-100">
              {resolution.flash_estimate.net_delta_kb >= 0 ? "+" : ""}
              {resolution.flash_estimate.net_delta_kb} KB
            </span>
          </span>
          {resolution.flash_estimate.device_flash_mb && (
            <span className="text-slate-400">
              Device Flash: {resolution.flash_estimate.device_flash_mb} MB
            </span>
          )}
        </div>
        {flashPct !== null && (
          <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className={`h-full rounded-full ${
                flashPct > 85 ? "bg-rose-500" : flashPct > 65 ? "bg-amber-400" : "bg-emerald-500"
              }`}
              style={{ width: `${flashPct}%` }}
            />
          </div>
        )}
        {resolution.flash_estimate.warnings.map((warn) => (
          <div key={warn} className="mt-2 flex items-start gap-1.5 text-xs text-amber-300">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>{warn}</span>
          </div>
        ))}
      </div>

      {/* Final ASU Package Arguments */}
      <div className="text-xs">
        <div className="mb-1 text-slate-400">Final ASU Package Arguments (`diff_packages=false`, additive + `-pkg` removals):</div>
        <code className="block overflow-x-auto rounded bg-slate-950 p-2 font-mono text-[11px] text-indigo-300">
          {resolution.final_asu_packages.join(" ") || "(base defaults only)"}
        </code>
      </div>
    </div>
  );
}
