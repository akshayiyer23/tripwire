import type { Metadata } from "next";

import { Lookup } from "@/components/lookup";

export const metadata: Metadata = {
  title: "Live lookup",
  description: "Score a commercial real estate firm tripwire doesn't track yet, live from public sources.",
};

export default function LookupPage() {
  return <Lookup />;
}
