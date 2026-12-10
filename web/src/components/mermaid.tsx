"use client";

import { useEffect, useId, useRef, useState } from "react";

// Renders a Mermaid diagram in the browser (the library loads only on pages that use it) and
// redraws it when the light / dark theme changes.
export function Mermaid({ code, label }: { code: string; label: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const id = useId().replace(/[^a-zA-Z0-9]/g, "");
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    async function draw() {
      try {
        const mermaid = (await import("mermaid")).default;
        const dark = document.documentElement.classList.contains("dark");
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          theme: dark ? "dark" : "neutral",
          fontFamily: "var(--font-geist-sans), ui-sans-serif, system-ui",
          flowchart: { curve: "basis", htmlLabels: false },
        });
        const { svg } = await mermaid.render(`m${id}${Date.now()}`, code);
        if (!cancelled && ref.current) ref.current.innerHTML = svg;
      } catch {
        if (!cancelled) setFailed(true);
      }
    }
    draw();
    const obs = new MutationObserver(draw);
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    return () => {
      cancelled = true;
      obs.disconnect();
    };
  }, [code, id]);

  return (
    <figure className="overflow-x-auto rounded-lg border border-border bg-surface p-4" aria-label={label}>
      {failed ? <pre className="text-xs text-muted">{code}</pre> : <div ref={ref} className="flex min-h-40 justify-center [&_svg]:max-w-full" />}
    </figure>
  );
}
