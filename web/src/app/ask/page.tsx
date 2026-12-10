import type { Metadata } from "next";

import { Ask } from "@/components/ask";

export const metadata: Metadata = {
  title: "Ask",
  description: "Ask tripwire about US commercial real estate firms and their buying signals. Every fact links to its source.",
};

export default function AskPage() {
  return <Ask />;
}
