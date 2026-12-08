# Clay round trip: hiring checks for firms the free sources can't read

tripwire tries free, public sources first: job-board APIs, enterprise ATS feeds, schema.org
markup, and Claude Haiku reading the careers page. What's left goes to Clay once a week.
Your Clay plan has no API or webhook, so the hand-off is a CSV out and a CSV back.

```
tripwire clay:export-hiring  ──►  Clay table  ──►  export CSV  ──►  tripwire clay:import-hiring
   (top 80 unchecked by fit)      (enrich)                           (layer 5 of the waterfall)
```

In the same table Clay also finds the **website domain** for firms we couldn't verify, and
optionally an **employee count**. Next run, tripwire checks those firms' own careers pages for
free, so each domain Clay finds can save credits in later weeks.

---

## 1. Export the firms

```bash
uv run tripwire run --config <your-config>          # fresh hiring checks first
uv run tripwire clay:export-hiring --config <your-config>          # top 80 by fit (default)
uv run tripwire clay:export-hiring --config <your-config> --all    # every unchecked firm
```

This writes `data/exports/clay_hiring_<config>_<date>.csv` (gitignored). It contains companies
only, no people:

| column | meaning |
|---|---|
| `tripwire_key` | **Don't edit.** tripwire matches rows on it when you import. |
| `company_name` | |
| `domain` | blank when we couldn't verify one |
| `careers_url` | the careers page we found, if any |
| `company_type`, `hq_state` | context for Clay's search |
| `needs_domain` | `yes` when `domain` is blank |
| `reason` | why the free layers couldn't check it (e.g. `jobs_on_dayforce_no_public_feed`) |

The command also prints a rough credit range for the file. Section 3 shows how to get a precise number.

## 2. Build the Clay table (one time)

1. In Clay: **New table → Import CSV**, pick the export file.
2. **Find the domain (only where it's missing).** Add *Enrich company → Find company domain*
   (or your workspace's equivalent company-enrichment column). Open the column's settings,
   set **Only run if** to `needs_domain = "yes"`, and map its output to a column called
   `domain_found`. If it also returns an employee count, map that to `employee_count`.
3. **Find open roles.** Pick **one** of these:
   - **A. "Find Open Jobs via Google Jobs"** (Clay docs list **1 credit per row**). Input: company
     name, plus domain if present. Map the jobs list to a column named `jobs`. Many results link
     to LinkedIn or Indeed listings. That's fine: tripwire stores the link, labels it
     **"via Google Jobs"**, and never fetches those sites.
   - **B. Claygent** (default model, about **1 credit per row**; stronger models cost more). Prompt:
     > List the company's current open job roles with a direct link to each posting. Only
     > include roles you found on a page you visited. Return JSON: `{"jobs": [{"title": "...",
     > "url": "...", "posted_at": "YYYY-MM-DD or null"}], "no_openings": true/false}`. Set
     > `no_openings` to true only if the company's own careers page says there are no openings.

     Map `jobs` and `no_openings` to columns with those exact names.
4. Clay bills **every row an enrichment runs on, even when it finds nothing**. Use "Only run
   if" to skip rows you don't need (e.g. skip the jobs column when `domain` and `domain_found`
   are both empty and the company name is generic).

## 3. Estimate credits before you run

Clay shows a credit estimate when you click **Run column** (and in each column's settings),
before anything is spent. Use it. To plan in advance:

```
credits ≈ rows × (credits per row for the jobs column)
        + rows where needs_domain = yes × (credits per row for the domain column)
```

With the first real export (top 80 by fit, **17 of which need a domain**):

| Setup | Jobs column | Domain column | Estimated credits per weekly run |
|---|---|---|---|
| Google Jobs + domain | 80 × 1 = 80 | 17 × 1 = 17 | **~97** |
| Claygent (default model) + domain | 80 × 1 = 80 | 17 × 1 = 17 | **~97** |
| Claygent (stronger model, ~3/row) + domain | 80 × 3 = 240 | 17 × 1 = 17 | **~257** |
| Both jobs columns (cross-check) | 160 | 17 | **~177** |

That's about 390–1,030 credits a month on a weekly cadence, and less over time: each domain
Clay finds lets tripwire check that firm's own careers page for free the following week. Check the per-row numbers in your
workspace, because Clay changes provider prices. Run the table on **10 rows first** and compare
the credits used against the estimate.

## 4. Export from Clay and import

1. In Clay: **Export → CSV** (all columns are fine; tripwire ignores the ones it doesn't use).
2. Import it:

```bash
uv run tripwire clay:import-hiring path/to/clay_export.csv --config <your-config>
uv run tripwire run --config <your-config>     # folds the results into the waterfall
uv run tripwire coverage --config <your-config>
```

The import prints what it loaded:

```
Imported 80 firms: 51 checked, 214 jobs (9 dropped for having no link), 27 domains,
12 employee counts. Unknown rows skipped: 0.
```

Rules applied on import:
- A job without a link is **dropped**: every signal needs a source URL.
- A firm counts as **checked** if Clay returned at least one linked job *or* `no_openings = true`.
- Clay results are reused for **8 days**, then the firm goes back in the next export.
- `domain_found` and `employee_count` are saved as overrides, with the Clay file as evidence.
  Domains we already verified from EDGAR are never overwritten.

## Weekly routine (about 10 minutes)

Monday: `tripwire run` → `clay:export-hiring` → upload to the same Clay table (replace rows) →
run columns → export → `clay:import-hiring` → `tripwire run`.

## PredictLeads via Clay, weekly (firms whose job boards block automated reads)

Some firms post jobs on boards tripwire is not allowed to read: Paycom (robots.txt disallows the
job list and its API), Dayforce (the job-search API refuses automated requests), UKG beyond its
featured jobs (`JobBoardView` is disallowed), ClearCompany (disallowed). Others have no board we
can find. For these, Clay's PredictLeads enrichment ("Find open jobs") returns the jobs a crawler
has already collected, with the date each was first seen.

1. `tripwire boards:discover --config <name>` first: it saves every board tripwire can read.
2. `tripwire clay:export-hiring --config <name>`: the firms still unchecked, top 80 by fit first.
3. In Clay, add "Find open jobs" (PredictLeads) and a formula column "Job Listings JSON" with
   `[{title, url, first_seen_at, location}]` (Clay returns at most 10 jobs per firm), plus
   "Total Job Count". Export the table to `data/imports/` (gitignored).
4. `tripwire clay:import-predictleads data/imports/<file>.csv --config <name>`, then `tripwire run`.

What the import does:

- Firms are matched on `tripwire_key`. A firm with "No Jobs Found" counts as checked, with zero
  corporate hiring.
- Same corporate-role filter and role weights as every other source. Hospitality, store and
  building roles are dropped. Every drop is logged in `data/exports/predictleads_import_log_<config>.csv`.
- `first_seen_at` is a real date: full recency weight, `confidence=normal`. Jobs first seen more
  than 90 days ago, or in the future, are dropped. The same job listed twice (LinkedIn and the
  ATS) within 7 days is kept once.
- Locations like "..., United States, Northern America" are US; Canada and other countries are
  non-US.
- "Total Job Count" is stored as the firm's hiring volume (`stg_companies.hiring_volume`) for the
  dashboard. It is never scored.

Coverage of the top 80 by fit: 71% on readable boards, 100% with this weekly PredictLeads pass.
