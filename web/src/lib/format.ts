import type { SignalType, Tier } from "./data";

export const SIGNAL_LABEL: Record<SignalType, string> = {
  hiring: "Hiring",
  acquisition_or_fund_close: "Deal / fund",
  new_leader: "New leader",
};

export const PROPERTY_LABEL: Record<string, string> = {
  multifamily: "Multifamily",
  industrial: "Industrial",
  office: "Office",
  retail: "Retail",
  net_lease: "Net lease",
  self_storage: "Self storage",
  healthcare: "Healthcare",
  hospitality: "Hospitality",
  data_centers: "Data centers",
  student_housing: "Student housing",
  manufactured_housing: "Manufactured housing",
  land: "Land",
};

export const TYPE_LABEL: Record<string, string> = {
  reit: "REIT",
  re_private_equity: "Real estate PE",
  re_investment_manager: "Investment manager",
  cre_lender: "CRE lender",
};

export const TIER_NOTE: Record<Tier, string> = {
  A: "Act now: strong, recent signals",
  B: "Warm: worth a look this week",
  C: "Watch: fits, little happening",
};

export function money(n: number | null | undefined): string {
  if (!n) return "";
  if (n >= 1e9) return `$${(n / 1e9).toFixed(2)}B`;
  if (n >= 1e6) return `$${(n / 1e6).toFixed(1)}M`;
  return `$${Math.round(n).toLocaleString("en-US")}`;
}

export function pct(n: number | null | undefined, digits = 0): string {
  return n == null ? "" : `${(n * 100).toFixed(digits)}%`;
}

export function day(d: string | null | undefined): string {
  return d ? d.slice(0, 10) : "";
}

export function sourceHost(url: string): string {
  try {
    return new URL(url).host.replace(/^www\./, "");
  } catch {
    return "source";
  }
}
