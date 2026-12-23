import { Eye, EyeOff } from "lucide-react";
import { useState } from "react";

interface Props {
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  className?: string;
  ariaLabel?: string;
}

export function SecretInput({
  value,
  onChange,
  placeholder,
  disabled = false,
  className = "",
  ariaLabel = "Toggle visibility",
}: Props) {
  const [revealed, setRevealed] = useState(false);

  return (
    <div className="relative">
      <input
        type={revealed ? "text" : "password"}
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className={`w-full rounded-lg border border-slate-700 bg-slate-950 py-2 pl-3 pr-9 text-slate-100 focus:border-indigo-500 focus:outline-none disabled:opacity-40 ${className}`}
      />
      <button
        type="button"
        disabled={disabled}
        onClick={() => setRevealed((r) => !r)}
        aria-label={revealed ? ariaLabel.replace(/^Reveal\b/i, "Hide") : ariaLabel}
        aria-pressed={revealed}
        title={revealed ? "Hide value" : "Reveal value"}
        className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200 disabled:pointer-events-none disabled:opacity-40"
      >
        {revealed ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
      </button>
    </div>
  );
}
