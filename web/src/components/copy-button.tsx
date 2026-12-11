"use client";

import { useState } from "react";

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      onClick={() => {
        void navigator.clipboard?.writeText(text);
        setDone(true);
        setTimeout(() => setDone(false), 1500);
      }}
      className="cursor-pointer rounded border border-border px-1.5 py-0.5 text-[11px] text-muted transition-colors duration-150 hover:border-accent hover:text-text"
    >
      {done ? "Copied" : label}
    </button>
  );
}
