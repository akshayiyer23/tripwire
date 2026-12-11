// Review queue order: most confident first, then the largest offering. One-word names ("Project",
// "Investor", "Marriott", "LCI") say too little to judge, so they wait behind "Show all".
import type { ReviewItem } from "./data";

const LEGAL = /\b(llc|l\.?p\.?|inc\.?|corp\.?|co\.?|ltd\.?|trust|fund|reit)\b/gi;

export function isGenericName(name: string): boolean {
  const words = name.replace(LEGAL, " ").replace(/[^A-Za-z0-9&' -]/g, " ").trim().split(/\s+/).filter(Boolean);
  return words.length <= 1;
}

export function orderReview(items: ReviewItem[], first = 20): { shown: ReviewItem[]; rest: ReviewItem[] } {
  const sorted = [...items].sort(
    (a, b) => (b.confidence ?? -1) - (a.confidence ?? -1) || (b.max_offering ?? -1) - (a.max_offering ?? -1),
  );
  const clear = sorted.filter((r) => !isGenericName(r.name));
  const generic = sorted.filter((r) => isGenericName(r.name));
  return { shown: clear.slice(0, first), rest: [...clear.slice(first), ...generic] };
}

/** "Chief Investment Officer (suggested title)" -> the title and whether it was suggested by a rule. */
export function splitTitle(t: string | null): { title: string | null; suggested: boolean } {
  if (!t) return { title: null, suggested: false };
  const m = t.match(/^(.*?)\s*\(suggested title\)$/);
  return m ? { title: m[1], suggested: true } : { title: t, suggested: false };
}
