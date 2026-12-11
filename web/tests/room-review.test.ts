import { describe, expect, it } from "vitest";

import type { ReviewItem } from "@/lib/room/data";
import { isGenericName, orderReview, splitTitle } from "@/lib/room/review";

const item = (name: string, confidence: number | null, max_offering: number | null): ReviewItem => ({
  candidate_key: name, name, firm_type: null, confidence, reason: null, evidence_url: null, max_offering, first_seen: null,
});

describe("review queue", () => {
  it("treats one-word names as too generic to judge", () => {
    for (const n of ["Project", "Investor", "Ryan", "LCI", "Marriott", "Bell LLC"]) expect(isGenericName(n)).toBe(true);
    expect(isGenericName("Grey Oaks Multifamily Capital")).toBe(false);
  });

  it("sorts by confidence, then offering size, and puts generic names behind Show all", () => {
    const { shown, rest } = orderReview(
      [item("Acme Realty Partners", 0.5, 10), item("Project", 0.9, 999), item("Zenith Capital Group", 0.5, 50), item("Nova Real Estate", 0.7, null)],
      2,
    );
    expect(shown.map((r) => r.name)).toEqual(["Nova Real Estate", "Zenith Capital Group"]);
    expect(rest.map((r) => r.name)).toEqual(["Acme Realty Partners", "Project"]);
  });

  it("labels a rule-based title", () => {
    expect(splitTitle("Chief Investment Officer (suggested title)")).toEqual({ title: "Chief Investment Officer", suggested: true });
    expect(splitTitle("CFO")).toEqual({ title: "CFO", suggested: false });
  });
});
