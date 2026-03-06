"use client";

const OPTIONS = [
  { value: "all", label: "All" },
  { value: "paper", label: "Paper" },
  { value: "live", label: "Live" },
] as const;

export type AccountFilter = "all" | "paper" | "live";

interface AccountToggleProps {
  value: AccountFilter;
  onChange: (value: AccountFilter) => void;
}

export default function AccountToggle({ value, onChange }: AccountToggleProps) {
  return (
    <div className="inline-flex gap-1 bg-bg-card border border-border rounded-lg p-1">
      {OPTIONS.map((opt) => (
        <button
          key={opt.value}
          onClick={() => onChange(opt.value)}
          className={`px-3 py-1 rounded text-xs font-medium transition-colors ${
            value === opt.value
              ? "bg-accent/20 text-accent"
              : "text-text-secondary hover:bg-bg-hover"
          }`}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );
}
