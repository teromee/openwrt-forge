import { Rocket, X } from "lucide-react";
import { useEffect, useState } from "react";

interface Props {
  open: boolean;
  targetLabel: string;
  onConfirm: (selectedTypes: string[]) => void;
  onCancel: () => void;
}

const IMAGE_FORMAT_OPTIONS = [
  {
    id: "sysupgrade",
    label: "sysupgrade",
    description: "Standard upgrade image for routers already running OpenWrt.",
  },
  {
    id: "squashfs",
    label: "squashfs",
    description: "Compressed read-only SquashFS root filesystem with failsafe reset support.",
  },
  {
    id: "ext4",
    label: "ext4",
    description: "Writable Ext4 root filesystem image (common on x86/64, SD cards, and QEMU).",
  },
];

export function BuildOptionsModal({ open, targetLabel, onConfirm, onCancel }: Props) {
  const [selected, setSelected] = useState<string[]>(["sysupgrade", "squashfs"]);

  useEffect(() => {
    if (!open) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") onCancel();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onCancel]);

  if (!open) return null;

  function toggleType(id: string) {
    setSelected((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]
    );
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 p-4 backdrop-blur-sm"
      onClick={onCancel}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="build-options-title"
        className="w-full max-w-md rounded-2xl border border-slate-700 bg-slate-900 p-5 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header with top-right X */}
        <div className="flex items-start justify-between gap-3 border-b border-slate-800 pb-3">
          <div>
            <h3 id="build-options-title" className="text-base font-semibold text-slate-100">
              Select Firmware Image Formats
            </h3>
            <p className="mt-0.5 text-xs text-slate-400">
              Choose which image types to include for{" "}
              <span className="font-mono text-indigo-300">{targetLabel}</span>
            </p>
          </div>
          <button
            type="button"
            onClick={onCancel}
            aria-label="Close dialog"
            className="rounded-lg p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Checkboxes */}
        <div className="mt-4 space-y-2.5">
          {IMAGE_FORMAT_OPTIONS.map((opt) => {
            const checked = selected.includes(opt.id);
            return (
              <label
                key={opt.id}
                className={`flex cursor-pointer items-start gap-3 rounded-xl border p-3 transition ${
                  checked
                    ? "border-indigo-500/60 bg-indigo-500/10"
                    : "border-slate-800 bg-slate-950/60 hover:border-slate-700"
                }`}
              >
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={() => toggleType(opt.id)}
                  className="mt-0.5 h-4 w-4 rounded border-slate-600 bg-slate-900 text-indigo-500 focus:ring-indigo-500"
                />
                <div>
                  <div className="font-mono text-sm font-semibold text-slate-100">
                    {opt.label}
                  </div>
                  <div className="text-xs text-slate-400">{opt.description}</div>
                </div>
              </label>
            );
          })}
        </div>

        <p className="mt-3 text-[11px] text-slate-400">
          Note: OpenWrt combines filesystem and image type on most routers—for example, selecting{" "}
          <span className="font-mono text-slate-300">squashfs</span> and{" "}
          <span className="font-mono text-slate-300">sysupgrade</span> produces a single{" "}
          <span className="font-mono text-indigo-300">squashfs-sysupgrade.bin</span> file.
        </p>

        {selected.length === 0 && (
          <p className="mt-3 text-xs text-amber-300">
            Select at least one image format to continue.
          </p>
        )}

        {/* Footer: Cancel & OK */}
        <div className="mt-5 flex items-center justify-end gap-2 border-t border-slate-800 pt-4">
          <button
            type="button"
            onClick={onCancel}
            className="rounded-lg border border-slate-700 bg-slate-950 px-4 py-2 text-xs font-medium text-slate-300 hover:bg-slate-800"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={selected.length === 0}
            onClick={() => onConfirm(selected)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-40"
          >
            <Rocket className="h-3.5 w-3.5" />
            OK
          </button>
        </div>
      </div>
    </div>
  );
}
