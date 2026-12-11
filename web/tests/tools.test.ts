import { describe, expect, it } from "vitest";

import { TOOLS, compareFirms, filterFirms, getFirm, listChanges, runTool, searchFirms } from "@/lib/agent/tools";

import { TODAY, data } from "./fixture";

describe("search_firms", () => {
  it("finds firms by partial name, best rank first", () => {
    const r = searchFirms(data, { name: "prolog" }) as { matches: { firm_id: string }[] };
    expect(r.matches.map((m) => m.firm_id)).toEqual(["prologis-ecd761"]);
  });
  it("says so when nothing matches", () => {
    const r = searchFirms(data, { name: "Blackrock Widgets" }) as { matches: unknown[]; note: string };
    expect(r.matches).toEqual([]);
    expect(r.note).toMatch(/No tracked firm/);
  });
  it("needs a name", () => expect(searchFirms(data, {})).toHaveProperty("error"));
});

describe("get_firm", () => {
  it("returns the firm and its signals, non-US ones listed apart as not scored", () => {
    type S = { signal_id: string; scored: boolean };
    const r = getFirm(data, { firm_id: "prologis-ecd761" }) as { firm: { name: string }; signals: S[]; not_scored_outside_us: S[] };
    expect(r.firm.name).toBe("Prologis");
    expect(r.signals.map((s) => s.signal_id)).toEqual(["s1"]);
    expect(r.not_scored_outside_us.map((s) => [s.signal_id, s.scored])).toEqual([["s2", false]]);
  });
  it("labels support roles and never sends source URLs to the model", () => {
    const r = getFirm(data, { firm_id: "hines-1" }) as { signals: { signal_id: string; role: string }[] };
    expect(r.signals.find((s) => s.signal_id === "s5")?.role).toBe("support role");
    expect(JSON.stringify(r)).not.toContain("https://");
  });
  it("rejects an unknown id", () => expect(getFirm(data, { firm_id: "nope" })).toHaveProperty("error"));
});

describe("filter_firms", () => {
  it("filters by hiring team, US signals only", () => {
    const r = filterFirms(data, { role_categories: ["data_ai"] }, TODAY) as { firms: { firm_id: string; matching_signals: { signal_id: string }[] }[] };
    expect(r.firms.map((f) => f.firm_id)).toEqual(["prologis-ecd761"]);
    expect(r.firms[0].matching_signals.map((s) => s.signal_id)).toEqual(["s1"]); // Amsterdam role left out
  });
  it("filters by state, property type and signal type together", () => {
    const r = filterFirms(data, { states: ["tx"], property_types: ["multifamily"], signal_types: ["new_leader"] }, TODAY) as { firms: { firm_id: string }[] };
    expect(r.firms.map((f) => f.firm_id)).toEqual(["acme-x"]);
  });
  it("finds recent discoveries", () => {
    const r = filterFirms(data, { discovered_only: true, days: 7 }, TODAY) as { firms: { firm_id: string }[] };
    expect(r.firms.map((f) => f.firm_id)).toEqual(["acme-x"]);
  });
  it("separates fund raises from acquisitions", () => {
    const r = filterFirms(data, { deal_kinds: ["fund_raise", "fund_close"] }, TODAY) as { total: number };
    expect(r.total).toBe(0); // UDR's only deal is an acquisition
    const a = filterFirms(data, { deal_kinds: ["acquisition"] }, TODAY) as { firms: { firm_id: string }[] };
    expect(a.firms.map((f) => f.firm_id)).toEqual(["udr-a7dea8"]);
  });
  it("applies a time window to signals", () => {
    const r = filterFirms(data, { signal_types: ["acquisition_or_fund_close"], days: 10 }, TODAY) as { total: number };
    expect(r.total).toBe(0); // UDR's deal is 20 days old
  });
  it("ignores unknown enum values and clamps the limit", () => {
    const r = filterFirms(data, { role_categories: ["DROP TABLE"], limit: 999 }, TODAY) as { firms: unknown[] };
    expect(r.firms.length).toBe(4); // bad filter ignored, all firms, limit clamped to 25
  });
});

describe("list_changes", () => {
  it("returns the latest run's changes with citable ids", () => {
    const r = listChanges(data, { days: 1 }, TODAY) as { changes: { change_id: string }[] };
    expect(r.changes.map((c) => c.change_id)).toEqual(["change:7"]);
  });
});

describe("compare_firms", () => {
  it("compares two firms with their strongest US signals", () => {
    const r = compareFirms(data, { firm_ids: ["udr-a7dea8", "prologis-ecd761"] }) as { firms: { name: string; top_signals: { signal_id: string }[] }[] };
    expect(r.firms.map((f) => f.name)).toEqual(["UDR", "Prologis"]);
    expect(r.firms[1].top_signals.map((s) => s.signal_id)).toEqual(["s1"]);
  });
  it("rejects unknown ids", () => expect(compareFirms(data, { firm_ids: ["udr-a7dea8", "x"] })).toHaveProperty("error"));
});

describe("runTool", () => {
  it("collects every id a tool returned (the ids an answer may cite)", () => {
    const r = runTool(data, "get_firm", { firm_id: "udr-a7dea8" }, TODAY);
    expect(r.ids).toEqual(expect.arrayContaining(["udr-a7dea8", "s3"]));
  });
  it("get_lookup matches the name asked to the firm's full legal name, both ways", () => {
    const legal = { ...data, lookups: [{ ...data.lookups![0], query: "BRIDGE INVESTMENT GROUP HOLDINGS INC" }] };
    expect(runTool(legal, "get_lookup", { name: "Bridge Investment Group" }).result).toMatchObject({ found: true });
    expect(runTool(data, "get_lookup", { name: "Bridge Investment Group Holdings Inc." }).result).toMatchObject({ found: true });
    expect(runTool(data, "get_lookup", { name: "Stockbridge" }).result).toMatchObject({ found: false });
  });
  it("start_lookup only offers a lookup; it runs nothing", () => {
    expect(runTool(data, "start_lookup", { name: "Bridge Investment Group" }).result).toMatchObject({ offered: true, name: "Bridge Investment Group" });
  });
  it("get_lookup finds a recent live lookup and makes it citable", () => {
    const r = runTool(data, "get_lookup", { name: "bridge investment" });
    expect(r.result).toMatchObject({ found: true, verdict: "WATCH", score: 19 });
    expect(r.ids).toEqual(["lookup:lk1", "lookup:lk1:0"]);
    expect(runTool(data, "get_lookup", { name: "Nobody Holdings" }).result).toMatchObject({ found: false });
  });
  it("every tool has a schema and the model can't write SQL", () => {
    expect(TOOLS.map((t) => t.name)).toEqual([
      "search_firms", "get_firm", "filter_firms", "list_changes", "compare_firms", "get_lookup", "start_lookup", "answer",
    ]);
    expect(JSON.stringify(TOOLS).toLowerCase()).not.toMatch(/\bsql\b|query string/);
  });
});
