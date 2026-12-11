# Build log

Every bug, surprise, and fix, in order. This feeds the README's "What broke and how I fixed it".

Format: **what happened** → **why** → **fix** → **lesson**.

---

## Stage 1: scaffold + company universe (2026-12-06)

### 1. EDGAR rejected my page size
- **What:** `browse-edgar?...&count=3` returned `Invalid count ... Count must be one of: 10, 20, ... 100, 500.` as plain text, not XML.
- **Why:** The SIC company listing only accepts fixed page sizes.
- **Fix:** Pages of 100, and `parse_sic_atom` is tested against a saved real response.
- **Lesson:** Free government APIs have undocumented edges. Save a real response as a fixture before writing the parser.

### 2. EDGAR knows every REIT but not its website
- **What:** All 194 EDGAR REITs came in with `domain = NULL`. The submissions API has a `website` field, but it was empty for every company checked (including large caps).
- **Why:** Filers rarely fill that field.
- **Impact:** Careers-page detection (Stage 2) needs a domain. Without one, a public REIT's hiring signal is always `unknown`.
- **Fix (planned, Stage 2):** Resolve domains from Wikidata's free SPARQL API (CIK → official website). If that finds nothing, the domain stays blank. It's never guessed from the name.

### 3. My own test files leaked the pitch's customer list
- **What:** I wrote exclusion tests using the real excluded-customer names, and a docstring example used one of them. The repo is public, so this would have published who the seller's customers are.
- **Fix:** Tests use fictional firms now. A new test, `tests/test_privacy.py`, loads every private (gitignored) config on the machine and fails if its name or any excluded customer's name appears in any file git would commit. On its first run it caught one more leak, in a docstring in `config.py`.
- **Lesson:** "Don't name X in public files" has to be enforced by a test. A rule people are supposed to remember will slip.

### 4. Run history was always one run behind
- **What:** dbt builds `gold.run_history` in the middle of a run, before the run's final stats are written.
- **Fix:** The run is logged as `running` at the start and updated to `success`/`failed` with cost and runtime at the end. The dashboard export (Stage 6) reads the final row.

### 5. The real world moved under the seed list
- `gtispartners.com` now redirects to `brightshore.com` (a rebrand), so the seed uses the current name and domain.
- Kennedy Wilson has no ticker in SEC's current listings, so it's seeded without one rather than with a stale ticker.
- 6 of the 30 domains I checked return 403/405 or time out for non-browser clients (bot protection). Careers detection has to treat that as `unknown`, not as an error.

### Stage 1 numbers
| Metric | Value |
|---|---|
| Listed REITs found via EDGAR SIC 6798 | 197 (of ~1,200 historical filers) |
| Seed firms (PE / lenders / managers) | 26 in the public seed file + 2 in the private one |
| Existing customers excluded | 4 of 4 |
| Full universe build, cold | 13 EDGAR calls, 8.9s, $0.00 |
| Full universe build, cached (`--offline`) | 0 calls, 2.9s, $0.00 |

---

## Stage 2 research: hiring sources (2026-12-06)

A probe over all 218 firms (honest User-Agent, robots.txt checked on every host, 1 req/s per host, everything cached) took 48s, made 839 requests, and cost $0.

### 6. Most REITs have no website on record, and the obvious fixes return wrong answers
- **What:** Wikidata matched on SEC CIK found only 54 of 194 REIT domains, and some were wrong. One hotel REIT came back with an unrelated company's site, a mortgage REIT came back with an Australian construction firm, and one REIT got another REIT's apartment site.
- **Second source:** the website mentioned in each REIT's own 8-K press-release exhibit on EDGAR. Taking the most common `www.` domain picked the filing agent (`dfinsolutions.com`) or a law firm about 10% of the time.
- **Fix:** collect candidates from both sources, then keep only a domain that contains a distinctive word from the company name or the ticker. The company's own 8-K is preferred over Wikidata. Anything that fails stays blank.
- **Result:** 143/194 verified (74%). One false positive remained (a proxy-voting microsite), so `proxyvote` is now blocked.

### 7. Two "companies" were the same REIT twice
- "ERP Operating LP" and "Empire State Realty OP" are operating-partnership filers that sit behind EQR and ESRT. They were in the universe as separate accounts. **Fix:** drop operating-partnership filers (`OP`, `Operating Partnership`) from the EDGAR universe.

### 8. My rate limiter slowed every host down to the slowest one
- The Stage 1 limiter held one global lock while sleeping, so waiting on `sec.gov` also blocked requests to `greenhouse.io`. **Fix:** a separate lock for each host.

### 9. Sources skipped or changed, and why
| Source | Decision | Why |
|---|---|---|
| SmartRecruiters | **skipped** | The API is documented, but `api.smartrecruiters.com/robots.txt` disallows every bot except LinkedInBot. 0 of our firms use it. |
| UKG / UltiPro JSON (`JobBoardView/LoadSearchResults`) | **replaced** | robots.txt disallows `*/JobBoardView`. The job-board page itself is allowed and already contains the job list as JSON, so we read that instead. |
| Adzuna | **skipped** | Its terms say free use excludes *"sales prospecting or lead generation, [which] requires our written agreement."* `api.adzuna.com/robots.txt` also disallows `/`. |
| LinkedIn / Indeed | **never used** | Excluded by rule. Links to them on careers pages are ignored. |
| schema.org JSON-LD | **kept, low yield** | 0 of 105 careers landing pages had `JobPosting` markup. It lives on individual job pages, which we only reach once we already have a list. |

### 10. Detection false positives
- The Workable regex matched the slug `j` from an unrelated URL, and iCIMS matched `www.icims.com` and a different REIT's intranet subdomain. **Fix:** a slug blocklist, and the slug must return a valid board before it counts.

---

## Stage 2 build: hiring waterfall (2026-12-06)

### 11. The extra ATS readers: three worked, two didn't
| Platform | Result |
|---|---|
| ADP Workforce Now | ✅ public `job-requisitions` JSON that its career center loads. Two big REITs returned 0 openings. That looked suspicious, so I tested 4 other ADP boards: they returned 14, 5, 1 and 15 jobs, so 0 is a real "no openings". |
| Paylocity | ✅ the job list is embedded in the board page (`window.pageData`) |
| Oracle HCM | ✅ public `recruitingCEJobRequisitions` REST feed, with real posted dates |
| Dayforce | ❌ the job-search API returns **403 Forbidden**, so skipped. These firms go to Haiku, then Clay. |
| Paycom | ❌ robots.txt disallows everything except the portal shell and `/api/ats/job-postings/`, and that path returned an error page. Skipped. |

### 12. UKG only shows *featured* jobs on the page we're allowed to read
- The full UKG job list comes from `JobBoardView/LoadSearchResults`, which robots.txt disallows. The allowed board page embeds only `initialFeaturedOpportunities`.
- **Decision:** a UKG firm counts as checked only if it has at least one featured job, labeled "featured openings only". An empty featured list is **not** reported as "0 openings", because we can't know that.

### 13. External management: 52 REITs have no staff of their own
- 52 REITs (about 27% of the public universe) say in their 10-K that they're externally managed. Most also say "we do not have any employees". Their hiring happens at the manager (Blackstone, KKR, RMR, Ares, ...), so the honest status is `externally_managed`, with the manager's name and the 10-K as evidence. They're excluded from the coverage denominator.
- **Bugs fixed on the way:**
  - Ryman's "We do not have any employees *in our direct employment represented by collective bargaining*" read as "no employees". Fixed with a negative lookahead.
  - Healthpeak matched because *joint ventures* were "externally managed". The subject must now be "we" or "the Company".
  - Ares Commercial got **4,250 employees**, which is Ares's own headcount quoted in the REIT's 10-K. For externally managed REITs the count must be stated as "we had / the Company employed".
  - Manager names like "Manager are not fair" and "Other Blackstone Accounts" are rejected unless the name looks like an organization.
  - "Benefit Street Partners L" was cut off at the first period. Fixed.
- **Known misses (kept visible, not hidden):** one REIT's extracted "manager" is its hotel operator, and another's is a person. Each comes with the 10-K quote so it can be checked by hand.
- **Exception:** a REIT that is externally managed but reports its own staff (e.g. 223 employees in a lending unit) still goes through the hiring waterfall.

### 14. Inline XBRL leaked into the text
- CubeSmart's 10-K text began with thousands of `us-gaap:...Member` tokens from the hidden `<ix:header>` block. **Fix:** skip that tag. That one change recovered employee counts for several large filers.

### 15. Haiku layer: cheap, and it didn't invent anything
- Test on 5 real careers pages: **$0.0026 total** (about $0.0005 per page), 23,770 input / 528 output tokens.
- My "job titles are on this page" proxy over-counted. It matched navigation words like "Manager". Haiku correctly said "no job list" for those pages.
- Guardrail: every title Haiku returns must appear in the page text, and every link must be a real link on the page. On the test pages, 0 titles needed dropping.

### 16. Thread safety for the spend cap
- Careers pages are read 16 at a time. A plain "check, then call, then record" could let several calls pass the check at once and overshoot the $0.25 cap. **Fix:** each call reserves its worst-case cost under a lock before calling, then settles to the actual cost. A test fires 10 threads at a $0.01 cap: exactly 3 get through.

### 17. DuckDB refuses mixed connection modes in one process
- After dbt ran in-process, opening the same file `read_only=True` for the coverage report failed: *"Can't open a connection to same database file with a different configuration"*. **Fix:** use the same connection mode everywhere.

### 18. Python's robots.txt parser blocked pages the site explicitly allows
- **What:** every UKG firm came back "blocked", including boards with live featured jobs.
- **Why:** `urllib.robotparser` ignores `*` wildcards and uses the *first* matching rule. UKG's file is `Disallow: /` then `Allow: */JobBoard/`, so the stdlib parser never reached the Allow. That's the opposite of what the file says.
- **Fix:** a small parser that follows RFC 9309: `*` and `$` wildcards, the longest match wins, Allow wins a tie. It's tested against the real UKG, SmartRecruiters and Paycom files. UKG then counted for 7 more firms (+4 points of coverage).
- **Lesson:** my UKG test fixture was hand-formatted, so it passed while the real page failed. Fixtures are now slices of real responses.

### 19. "Data Center Construction" isn't a data hire
- **What:** spot-checking the 22 matching roles found "Director, Data Center Construction" and "Data Center Scheduler" counted as *data* roles, and an "Acquisitions – Future Openings Talent Pool" listing counted as an opening.
- **Fix:** `exclude_phrases` in the config (default: data center, data entry, talent pool, talent community). They cancel a keyword match.

### 20. A careers page linked to a dead job board
- One REIT's careers page points at an Oracle HCM tenant that answers *"Service Unavailable – DNS failure"*. The firm is now labeled `ats_feed_failed:oracle_hcm` instead of the generic "no job list", so the cause is visible.

### Stage 2 numbers (private pitch config, 218 firms)
| Metric | Value |
|---|---|
| Domains verified (EDGAR 8-K + Wikidata) | 143 of 194 public REITs; 169 of 218 firms overall |
| Externally managed, no staff (excluded from coverage) | 50 |
| **Hiring coverage, free layers** | **55 of 168 = 33%** |
| Hiring coverage, top 80 by fit | 38 of 80 = 48% |
| First full run | 604s; 3,568 EDGAR calls (one-time downloads, now cached) |
| Rerun | 81s, $0.0005 |
| Claude Haiku, full run | 62 pages, $0.0255 (cap $0.25) |

---

## Stage 3: events (acquisitions, fund raises, new leaders) (2026-12-07)

### 21. Google News RSS isn't allowed
- `news.google.com/robots.txt` says `Disallow: /` for every bot, with exceptions only for the homepage, topics, stories and publications pages. `/rss/search` isn't among them, so the planned Google News source is **skipped**.
- **Replacement:** sources that are allowed and dated:
  1. **EDGAR 8-Ks** (public firms): Item 2.01 (completed acquisitions), Item 5.02 (officer appointments), and the press releases attached as Exhibit 99.
  2. **Form D** (private fund raises) via EDGAR full-text search.
  3. **The company's own newsroom page** (private firms).
  4. **PR Newswire's real-estate RSS feeds**, which their robots.txt allows. They only cover about 3 days each, so they're read daily and history builds up over time.

### 22. GDELT rate-limited us to zero
- GDELT's DOC API is open and built for programmatic use, but it answered **HTTP 429** ("limit requests to one every 5 seconds") to a single request after a 30-second pause, and again after 100 seconds. It isn't reliable enough for a daily job, so it's **skipped**.
- GlobeNewswire's RSS index returned **403**. **Skipped.**

### 23. Item 2.01 means "acquisition **or disposition**"
- The first test labeled Rexford's and Brandywine's 2.01 filings as `disposition`: both *sold* assets. Item code alone would have produced false buying signals. Haiku labels each filing, and only `acquisition`, `fund_close` and `fund_raise` become signals.

### 24. A person's name leaked into an event headline
- Haiku was told never to output names, but one officer-change summary still read "...[name] will retire". **Fix:**
  - Item 5.02 events get a template headline ("Appointed Chief Investment Officer").
  - Raw headlines stay in the local, gitignored database.
  - The public export (Stage 6/8) will be built from templates, with a test that blocks raw headlines.
- **Lesson:** a prompt is a request. Privacy has to be enforced in code.

### 25. Form D: "amendment" doesn't mean "raised money"
- Most Form D/A filings are routine annual updates. **Rule:** an amendment is a signal only if `totalAmountSold` went **up** compared with the previous filing (each filing links to its predecessor). Example: Harrison Street fund X raised **$346.1M** between filings; a Stockbridge OP amendment with no change was labeled `other`.
- Funds are named by **brand**, not by firm ("Starwood Distressed Opportunity Fund", not "Starwood Capital Group"). A brand fallback found Walton Street (+$372.6M) and Clarion (+$1.18B). It also matched "Origin Story – The Gothics" to Origin Investments, a different issuer. **Fix:** one-word brands need at least 7 letters, and a brand match must be a pooled-fund or real-estate issuer.

### 26. Newsroom layouts break fixed rules, so Haiku reads them, with checks
- Walker & Dunlop's link text is "Learn More" with the headline outside the link; Greystone puts the date *inside* the link. Rule-based extraction found 0 items on all 6 test sites.
- **Fix:** Haiku lists the items. Every headline and every printed date must appear on the page, and links must be real links on the page. Haiku is called again only when the page's **set of links** changes, so daily reruns are cached.

### 27. My date parser shifted every month after September by one
- The month regex had both `sep` and `sept`, and I derived month numbers from the list position, so October became 11 and December became 13. "November 30, 2026" parsed as **2026-12-30**. The "date must parse" check dropped those items instead of storing wrong dates, which is how I found the bug. **Fix:** an explicit month table, plus tests for all 12 months and 8 formats.

### 28. A truncated LLM answer was billed but not counted
- Walker & Dunlop's newsroom had enough items that Haiku hit `max_tokens`. The SDK's `messages.parse` raised a JSON error **after** the API had billed the call, so the spend guard never saw that cost. **Fix:** call `messages.create` with `anthropic.transform_schema(...)`. Usage is recorded first, then the JSON is validated, and truncation raises a clear error.

### 29. Fixed rules didn't remove the old false signals
- **What:** after tightening the Form D matching, "Lineage Cell Therapeutics" was still a signal for Lineage (the REIT).
- **Why:** `raw_events` is append-only, and `stg_events` kept every distinct event from **every** run, so events created by the old, looser rules lived on.
- **Fix:** EDGAR, Form D and newsroom events are re-collected over their whole window on every run, so silver reads only the **latest run** for those sources. PR Newswire keeps all runs, because its feeds cover only about 3 days and history has to accumulate.
- **Lesson:** "append-only bronze" and "latest truth in silver" need an explicit rule for each source.

### 30. One-word firm names collide
- "Redwood Trust" reduced to `redwood` and matched four "Redwood … Road … P1 LLC" project entities. **Fix:** when a name reduces to one word, the issuer must start with the name as written minus legal forms ("redwood trust").
- Also: "Seven Hills … a Series of CGF2026 LLC" is a crowdfunding SPV (excluded), and "Healthcare Liquid Asset Fund" matched the generic brand "healthcare" (brands can no longer start with a generic word).
- **Known remaining false positive:** "Granite Creek RBIC Agribusiness, L.P." matched Granite REIT. Its filing lists the same fund type as genuine real-estate funds ("Other Investment Fund"), so no field separates them. I left it in rather than add a one-off name rule; the eval will count it.

### 31. Half-applied scripted edit
- A scripted find-and-replace hit code the formatter had already reflowed, so only half of it applied: `dropped` became a dict in one place and stayed an int in another. Every newsroom that had any item to drop crashed (17 companies), and the `_safe` wrapper hid it as a count. **Fix:** corrected the code, made the drop reasons explicit, and replayed the run offline with tracebacks printed. **Lesson:** edit formatted code with an exact-match edit tool, and never let a catch-all hide the first traceback.

### Stage 3 numbers (private pitch config, 218 firms)
| Metric | Value |
|---|---|
| Events labeled (latest run) | 458 (8-K 365, Form D 26, newsroom 67) |
| **Signals** | **72 across 39 firms** |
| from 8-Ks | 33 acquisition (22 firms) + 1 new leader (CIO) |
| from Form D | 24 fund raises (17 firms) |
| from newsrooms | 14 acquisition / fund close (6 firms) |
| Firms with an event signal inside the scoring windows (90d / 180d) | 30 |
| Firms with both a matching hiring role and an event signal | 4 |
| 8-K officer changes found / matching your buyer titles | 73 / 1 (most are CFO/CEO/director moves) |
| Newsroom items dropped for having no date on the page | 115 (headline-not-on-page: 0) |
| Known false positives after fixes | 1 Form D collision, ~2 merger targets labeled as buyers |
| Cost: first full labeling / after prompt change / daily rerun | $0.115 / $0.101 / ~$0.004–0.007 |
| Runtime, daily rerun | ~2 minutes |

## Stage 4: scoring v1

### 32. Agency mortgage REITs marked poor fit from their 10-K, not their name
- The seller's buyers own or lend on commercial property, so residential / agency mortgage REITs are a poor fit. A name list would miss some and catch others, so the 10-K business section is counted instead: residential terms (agency RMBS, residential mortgage loans, ...) vs commercial terms. Rule: 20+ residential hits and more than twice the commercial hits.
- Result: 15 firms flagged (AGNC, Annaly, Two Harbors, MFA, ARMOUR, Chimera, Invesco Mortgage, PennyMac, Orchid Island, Rithm, Cherry Hill, TPG Mortgage, Ellington, Bimini, Adamas). Commercial lenders stay in.
- Two borderline firms (Dynex: agency multifamily CMBS; Redwood Trust) stayed "good" by the rule; they are set to poor with `fit.overrides: {DX: poor, RWT: poor}` in the private config.

### 33. Expanded leader titles: 1 match became 16
- Adding CFO, COO, CTO, CIO (technology), Head of Portfolio Management and Head of Fund Reporting / IR to the new-leader titles and replaying the cached 8-K labels: 1 match (1 firm) became 16 (12 firms), at $0. 13 of the 16 are CFO appointments.

### 34. Nobody reaches tier A
- With real data the top score is 54 (tier A starts at 60), so the A tier is empty: 7 B, 211 C. The thresholds were set before there was data. Not changed here: Stage 6 recalibrates them together with the pattern multipliers.

## Stage 5: buyers, research, drafts

### 35. Apollo cost model
- People API Search is free (0 credits) but returns only a first name, an obfuscated last name and a title. People Match by Apollo id costs 1 credit and returns the full name, LinkedIn and employment history. Emails and phones are never requested (reveal flags off). Every response is cached for 90 days, and a rerun costs 0 credits.
- The search must be allowed for the key: a key without that endpoint in its scope gets `403 API_INACCESSIBLE`. 403s are not cached, so fixing the key needs no cache clean-up.

### 36. The buyer depends on the signal
- One fixed title list picked the same kind of person for every firm. Now each signal points to a rule (deal / fund close -> CIO, Head of Acquisitions, Head of Investments; analyst hiring -> Head of Acquisitions, Head of Asset Management; new CFO / COO / CIO -> that person; ops / data / tech hiring -> COO, Head of Data, Head of Technology). CFO / COO is a fallback only when no title from any rule exists at the firm. Each buyer row records the rule that picked it. A new-leader buyer must have started within 120 days of the announcement, or they are probably the predecessor and are dropped.

### 37. US first, and why the top account dropped to 25th
- Every signal now gets US / non-US / unknown from the words in its location, headline, page and facts (a word list, so every call can be explained). Hines, the top score, turned out to be all non-US: an Amsterdam acquisition, a Nordic platform investment, a European fund, and a job post that iCIMS lists in Madrid / Barcelona. It stays in the export, flagged "non-US only", below the 24 firms with US or unknown signals.
- iCIMS shows a job's location only in its `?in_iframe=1` view, so research reads that view.

### 38. iCIMS titles started with "Title "
- iCIMS puts a screen-reader label inside each job link. The parser now drops elements with the `field-label` class before reading the title. Test added on the real fixture.

### 39. Granite Creek fixed after all
- Entry 30 left "Granite Creek RBIC Agribusiness" as a known false positive. It reached the top 25, where it would have been written about, so brand-only matches now skip fund names with non-real-estate words (agribusiness, RBIC, SBIC, venture, biotech, crypto). Granite REIT left the top 25.

### 40. A fact check that read only the quote rejected true facts
- Research facts must be on the page. The first version checked each fact against the model's short quote, so "across Norway, Sweden and Denmark" failed when the quote held only "Norway". The quote must still be on the page word for word, but the fact's numbers and names are now checked against the whole page. Possessives and hyphens ("Relog's", "Hines-backed") are checked word by word.

### 41. Form D wording the model misread
- The headline "($417.0M of undisclosed total)" was meant as "$417.0M sold so far, target not disclosed". A draft turned it into "$417.0M still undisclosed", which is wrong, and no number check can catch it because the number is right. The headline now says "($417.0M sold so far; target undisclosed)". **Lesson:** generated text inherits any ambiguity in our own templates.

### 42. Drafting hit max_tokens
- Asking the writer to "count" words made it think for ~2,000 tokens and run out at max_tokens=1500. The word removed, max_tokens raised to 3,000 to 4,000 (thinking counts), and a failed rewrite or follow-up now falls back to the template instead of stopping the run. The billed tokens of a failed call were still recorded against the cap.

### 43. Portability check fooled by part of the firm's name
- "Acme Harbor is growing" passed the "works for any firm" test because only "Acme" was removed and "Harbor" counted as a specific detail. Removing the firm now removes every word of its name. Found by a unit test.

### 44. Follow-ups that presume a reply
- A follow-up said "the underwriting load you mentioned". The reader never replied. Phrases like "you mentioned" now fail the check, and the prompt says they haven't replied.

### 45. Templates fired too often and all sounded the same
- 2 of 4 pilot openers fell back to the template because the judge wanted 4+ on every criterion; a draft scoring 5 / 4 / 4 / 3 lost to a plainer template. The judge now passes a draft that averages 4+ with nothing below 3.
- Every template used the same sentence 2 per pain, so a list of 25 would repeat itself. Now each pain has 3 to 5 sentence 2s with no 5-word run in common (a test checks this), a run-wide ledger rejects any opener whose sentence 2 shares a 5-word run with an earlier one, and "usually means" is allowed once per run. The writer is shown the sentence 2s already used.

### 46. Filing names in the copy
- "since its prior Form D" is jargon to a reader. Form D headlines now say what happened ("raised another $168.1M for its fund ($417.0M raised so far; target undisclosed)"), and "Form D", "8-K", "10-K" fail the opener and follow-up checks.
- Follow-ups may not repeat any 5-word run from their opener (one pilot follow-up reused the opener's whole question).

### 47. Non-CRE REITs marked poor fit from their 10-K
- Towers, data centers, billboards, timber, prisons, records storage and energy REITs don't invest in commercial property. Each 10-K is counted for sector words vs property-type words; a firm is flagged when all its sector words together reach 60 and outnumber property words 1.5 to 1. The label is the sector it mentions most.
- Tuning on all 189 10-Ks: the flagged firms score 179 to 777 sector words with at most 19 property words; the closest firm left in has 110 sector words against 272 property words.
- Three bugs found while tuning: bare "towers" matched office towers (Pillarstone; now only wireless / tower-business phrasing counts); SBA fell under the bar with the narrower words (fixed with tower-business phrases and the summed rule); Prologis looked like a data-center REIT because "logistics" and "distribution centers" weren't property words (added; bar raised from 40 to 60).
- 14 flagged: American Tower, Crown Castle, SBA, Digital Realty, Equinix, Iron Mountain, TerraVolt, Fermi, Power REIT, Lamar, OUTFRONT, CoreCivic, Rayonier, Weyerhaeuser. American Tower and Iron Mountain are labeled "data centers" (their 10-Ks say data center more than towers / records), which changes the label only, not the call. GEO Group, PotlatchDeltic and Uniti aren't in the universe.
- The sector counts are saved per filing, so retuning the rule needs no download.

### 48. A firm with no signal reached the top 25
- With 14 more firms at 0, the 24th slot went to a firm whose score was fit points alone. It has nothing to write about, so the top 25 now requires at least one live signal.

### 49. Clay signals import (`tripwire clay:import`)
- 64 firms. Jobs keep corporate roles only (acquisitions, investments, asset / portfolio management, IR, fund / corporate finance, data / tech); property-level roles are dropped with the reason logged. News is re-checked against its own summary: the firm must be the actor, sales and financings are not buying signals (33 sales, 5 financings dropped), reappointments and subsidiary / regional executives are not new leaders, a succession effective months out counts half, same-release deals collapse into one "deal activity" signal, and anything already found from SEC or newsrooms is skipped. Every drop is in `data/exports/clay_import_log_<config>.csv`.
- Rule bugs found on the dry run before anything was written: "resident" matched inside "Vice President" (dropped two asset-management VPs), the leader role picked "President" out of "Executive Vice President" (dropped four real C-suite hires), and "acquisition" didn't match the stem "acquir".
- Lineage's job dates were all 10 months old (a requisition date, not a posting date): when every dated job at a firm is over 180 days old, the dates are discarded and logged.

### 50. Board URLs from Clay, and two new readers
- Clay's job-board URLs are saved per firm and read directly, before any site scan. Jobvite and Taleo (no robots.txt on either host) got readers; Kilroy's newer UKG domain is recognized but, like every UKG board, only the featured list is allowed.
- Coverage 55 / 168 (33%) -> 73 / 168 (43%); top 80 by fit 48% -> 58%.

### 51. Workday boards stopped at 40 postings
- Workday sends the job total only with the first page; later pages say 0, so the reader stopped after page 2 on every board. Every big board showed exactly 40. Fixed (the first page's total is kept, up to 50 pages) with a regression test: 21 boards now return 1,007 postings (Lineage 307, Simon 165).

### 52. A new board made old postings look new
- The "already open when we first looked" rule used the firm's first check. A board first read today via a URL Clay found (Heitman's Jobvite) made its long-open internship look posted today (+40). The rule now uses the first read of that board (per source). Clay's own undated jobs still count as first seen on import, as asked.

### 53. A real name in my own test comment
- The new privacy test (no names from the Clay export in tracked files) failed on a comment I had written in that test. Replaced with a fictional name. The test works.

## Stage 5 full run

### 54. Scoring changes before the run
- Undated jobs (Clay "unknown" and boards without dates) are all scored at an assumed age of 30 days (half weight) and tagged confidence=low; this replaced the per-board first-check rule in #52.
- New CEOs count in SEC and Clay data at 15 of 20 points (`ceo_leader_factor`); a change that takes effect months out keeps the half weight on top. EastGroup's 2027 succession came from an 8-K first, whose summary (dropped because it names people) had lost the effective date, so the date Clay found is carried onto that signal.
- Sales and financings of $100M+ are "capital to redeploy" at half a deal's weight (15 Clay items added back, 11 SEC dispositions); smaller ones stay dropped. Also catches the firm as seller in someone else's sentence ("Brookdale ... acquisition from Welltower").
- Hiring by role: full weight for deal, asset / portfolio, IR and data / AI roles; half for accounting, tax, finance and general IT / software. Diminishing returns over distinct roles (1st full, 2nd +50%, 3rd+ +25%), capped at 40.

### 55. Buyers outside the US
- The first full run picked a Head of UK Acquisitions, a Head of European Investments and a CIO for Canada. Titles naming a non-US place are now dropped at search time (free), and titles scoped to a business unit ("CIO, LaSalle Securities") rank below firm-wide ones. 6 replacements cost 6 credits.

### 56. Too many templates (19 of 28 on the first run, 7 of 28 after fixes)
- The writer copied the pain phrase word for word, so every second opener with the same pain broke the no-repeat rule. The pain is now given as an idea to put in its own words; each pain has 6 to 8 template variants; a repeat now needs a 5-word run with 3 content words (not "the same people so is").
- Paraphrased sentence 2s start with ordinary words ("Pulling numbers..."), which the name check flagged; a sentence's first word is now exempt unless it is a place.
- "W. P. Carey" was split into 4 sentences (initials), and "JBG" was too short to count as the firm's name.

### 57. New leaders are the buyer, named by the announcement
- One firm's new CIO wasn't in Apollo yet, so the buyer fell back to the CFO. When a firm has a new CFO / COO / CIO, the buyer is now that person, read from the announcement already in our data (buyer_source=announcement, 0 credits); Apollo only fills any remaining slot, and the CFO / COO fallback stays off once a rule buyer exists. The name is also looked for on the source page: Business Wire refused (403) and one SEC link Clay gave was a 404, so both are flagged "check the link" in the private export.

### 58. Plain words
- A judge criterion "sounds like a real person talking" (must be 4+), with examples per score. The first pass scored almost everything 3, including fine lines; anchoring each score with an example fixed that. The writer is told to retell the fact the way you'd say it ("mostly in Florida", not "predominantly located across"). 26 drafts scored: 18 openers and 5 follow-ups re-drafted, 3 kept. A re-drafted follow-up must keep the question that fits the reader's job (a first version asked a COO about underwriting).

### 59. Brand names
- All-caps SEC names became "Eastgroup" and "Jbg Smith". A brand now replaces the SEC name only when the SEC name is all caps and the brand is the same words properly capitalized, or when it is a short acronym that is the firm's domain (AMH at amh.com, UDR). Our own sentences written with the old form are rebranded at export.

## Stage 5A: hiring coverage push

### 60. Top 80 by fit counted poor-fit firms
- The coverage report built "top 80 by fit" without each firm's 10-K business focus, so American Tower, SBA, Digital Realty and four agency mREITs were in it. Fixed: the true baseline was 51 / 80 (64%), not 46 / 80.

### 61. Robots and terms, re-checked per vendor
- Allowed and now read: Phenom career sites (MAA, Howard Hughes), SAP SuccessFactors sites (Sun), iCIMS (JBG SMITH), ADP (UMH), Workday (ELS, after a fix for a posting with no title on a later page).
- Allowed but refused: Dayforce's job-search API answers 403 to automated requests (its new portal page is allowed but holds no jobs); Aimco's Workday board refuses its feed. Not pushed past.
- Disallowed: Paycom's job list and API (only an empty career-page shell is allowed), UKG's full list (`JobBoardView`), ClearCompany.
- `tripwire boards:discover` reads the raw HTML of each unchecked firm's careers page (ours and Clay's) for vendor markers, tests each board, and saves the first that returns jobs.
- Top 80 coverage 64% -> 71%. The other 23 firms are in the weekly Clay export with the reason.

### 62. Every job's fields
- Jobs now carry department (from Jobvite sections, Taleo categories, Phenom categories), and silver derives seniority (executive / senior / mid / entry) and role category from the title, alongside title, location, posted date or first seen, and URL.

### 63. PredictLeads via Clay closes the coverage gap
- The 23 top-80 firms we can't read (Paycom, Dayforce, UKG, ClearCompany, no board) came back from Clay's PredictLeads enrichment: 116 jobs, 29 corporate roles kept (65 property / hospitality / store roles and 19 off-list roles dropped, 3 older than 90 days), 7 firms with no jobs found. All 23 count as checked: top-80 coverage 71% -> 100%.
- First-seen dates are real crawler dates, so these jobs score at full recency with confidence=normal. Total Job Count is kept as hiring volume, not scored.

### 64. Every UKG job had the same URL
- PredictLeads gives each job at a UKG firm the board URL, and a posting was identified by URL alone, so Welltower's 6 roles became 1 and UDR's 4 became 1. Keying on URL + title instead fixed that but split one Hines posting in two (its title changed when the iCIMS parser was fixed in #38), and moved the posting ids that research had tied a location to. The rule now: the title joins the key only when one URL carries several titles in the same run.

### 65. "Asset Manager" didn't count as asset management
- The role patterns said "asset management", so Kilroy's and Arbor's "Asset Manager" roles fell to half weight or off the list. Now "asset manag".

### 66. "Portfolio" isn't always investment work
- Kimco's top role, "Senior Associate, National Tenant Portfolio", counted at full weight because of the word "portfolio". Now "portfolio" counts only as portfolio management / manager / analyst, and tenant, leasing and property-portfolio titles are leasing / property roles that never score. Kimco: 71.1 (A) -> 57.8 (B).

### 67. Buyers by the firm's strongest signal, and an estimate that ran short
- Data / tech hiring now looks for a Chief Data Officer, CTO or Head of Data before a COO; asset-management hiring adds EVP Asset Management. That found rule buyers at two firms (asset-management VPs at one, the CTO at the other) instead of CFOs, but the 2-slot firms then used both slots, so the 8 credits ran out before the last three firms. The estimate had assumed 1 fallback buyer each. One credit went to a match that returned no person; Apollo doesn't charge for those, but our counter books every paid call.

### 68. A sale is capital to redeploy, not a deal to underwrite
- One firm's openers led with a sale and described it as more properties to vet. Sales and refinancings are now recognized as such: a purchase always leads ahead of a sale, and a sale's pain is "money from the sale that has to be put back to work". Four new template lines for it.

## Stage 6: scoring v2

### 69. Patterns, caps, explanations, display score, tiers
- Low-confidence hiring (only jobs with no posted date) is capped at 25 points.
- Pattern multipliers from the seed: signals picking up (+10% when the last 30 days hold 2+ signals and twice the 180-day monthly pace), deploying new capital (fund close / raise + hiring, +15%), new leader building a team (+15%).
- `gold.account_explanations`: a plain-English why-now and a score breakdown for every account, built from signal headlines and fixed phrases (no model).
- `display_score` = the score capped at 100 (UDR's 125.7 reads 100); tiers and ranks use the raw score.
- Tier cut-offs from the real distribution (`tripwire tiers:calibrate`): A = 90th percentile (58), B = 60th (37), among the 58 firms with a live signal. 6 A, 18 B.

### 70. The point-in-time backtest, and what it can't say yet
- Every signal now has `known_on` (posted date, first seen, or filing date) and the gold layer only uses signals known on the scoring date; a dbt test enforces it. `tripwire backtest` rebuilds gold "as of" 90 and 180 days ago into its own schema with the same models.
- 90 days ago: only 12 of 102 fit-passing firms had a signal we could have known; 8 of them (67%) had a new deal / fund / leader event in the next 90 days vs a 46% base rate (90% of random 25s: 32% to 60%). Lift 1.45x on 12 firms: suggestive, not proof. Hiring-only can't be measured: only 3 jobs had posted dates by then and none at a firm that passes fit.
- 180 days ago: nothing to score. Events were collected for the last 90 (deals) / 180 (leaders) days only, and job boards don't keep closed postings.
- Biases to keep in mind: inputs and outcomes come from the same feeds, and firms that file keep filing (persistence), which flatters event-based scores.

### 71. A year of SEC history, and a backtest that can be measured
- `tripwire backfill` collects 8-K and Form D events for the last 365 days for the firms that pass fit, in batches; backfill runs add to silver instead of replacing the daily run. Two batches: 411 events, 178 signals, $0.037 (most labels were already cached).
- Backtest outcome = a new deal / fund / leader event filed with the SEC in the next 90 days (SEC only, so it means the same at every horizon). 90 days ago: top 25 hit 48% (95% CI 30-67%) vs 21% for a random 25, lift 2.3x (1.5x-3.2x). 180 days ago: 44% (27-63%) vs 22%, lift 2.0x (1.2x-2.9x). (Superseded: see #90 for the corrected backtest.) Hiring-only is not measurable (no job history that far back).
- Caveat: the inputs are mostly SEC events too, and firms that file tend to keep filing; part of the lift is that persistence.

### 72. US-only patterns, the non-US watchlist
- Patterns count only US signals (a dbt macro holds the non-US place list; a test keeps it equal to geo.py). Starwood lost "new leader building a team" (its new leader is Europe-based).
- Firms whose only signals are non-US move from the top 25 to a "non-US watchlist" section in the export and digest; the next US firm takes the slot.

### 73. Buyer slots and the follow-up picker
- With `--firms`, the second-buyer rule used the position in the filtered list: one firm got two buyers and another none. Slots now follow the full ranking.
- The follow-up picker compared a fact's details with the opener by substring, so "I" (from "Analyst I") matched any "i": every fact looked used. Whole words now. Also: cleaner PredictLeads locations, "an" before a vowel, no repeated city, "points to / hints / indicates" banned in follow-ups, long template leads cut at "including".

## Stage 7: activation and morning delivery

### 74. One payload, four channels
- `tripwire daily`: a daily snapshot of scores and signal ids (yesterday's rebuilt point-in-time when missing), changes since yesterday stored in `bronze.raw_daily_changes` for the dashboard, then one alert payload for Slack (digest + cards, Block Kit limits enforced), HubSpot (companies / notes / tasks, dry run), an Instantly-ready CSV (no emails, ever) and an optional email digest that refuses any address but your own. Buyer titles only in anything shared.
- GitHub Actions `daily.yml` runs the example config on weekdays at 12:00 UTC; the private config runs only on your machine via `scripts/daily_local.sh`.

### 75. Interns, seniority and US-only lines
- Interns and internship programs count a quarter of a role and never lead an opener; openers lead with the most senior relevant role (a senior data engineer, not the intern).
- AMH's Senior Data Engineer was "unknown" location ("6 Locations"), so a US analyst outranked it under US-first. The Workday link names the place (`/job/Las-Vegas-NV/`), so the link is now the last geography source; "6 Locations" reads "across 6 locations".
- Why-now lines for a firm with any US signal use only US signals (Starwood's Europe-based leader is out of its line; the card still lists it, marked non-US, because it scores). Cards show the amount that happened ($168M raised), not the running total.

## Stage 8: feedback loop and tuning

### 76. Verdicts with a snapshot, recommendations with guard rails
- `tripwire feedback "<firm>" accept|dismiss [reason]`, `feedback:template` (the top 25 as a CSV to label) and `feedback:import`. Each verdict stores what the account looked like when you judged it (signal types, patterns, score, tier, rank); the latest verdict per firm counts. `gold.feedback_stats` gives acceptance rates per signal type and pattern.
- `tripwire tune` recommends a change only with 10+ verdicts overall and 5+ for that signal type or pattern, moves at most 25% per round, and says "keep" otherwise. `--apply` backs up the seeds, writes the change, rebuilds, and prints the eval before vs after (precision of your verdicts in the top 10 / 25, mean rank of accepted vs dismissed, backtest lift at 90 / 180 days). `--revert` restores the backup. Nothing tunes itself.

### 77. Openers state the fact, then ask
- Openers now fail the checks if they guess a motive ("points to", "tends to", "often means", "usually means", "suggests", "signals that", "indicates", "hints"), the same rule as follow-ups. Every template sentence 2 was rewritten as a plain question (16-20 words, so any fact plus question lands in 25-45 words). The template picker also skips a question that would be too short, too long or a repeat.
- Places read "City" or "City, ST": facts are normalized before the model sees them ("Cypress, Texas" -> "Cypress, TX", "Southfield, MI, US" -> "Southfield, MI"; a list of states is left alone), and a draft with a full state name fails the checks. Job titles in ALL CAPS are title-cased in openers, cards and why-now (a dbt macro mirrors the Python, a test keeps the acronym lists equal). "Engineer - ML" becomes "Engineer, ML" so the dash check doesn't drop the draft.
- Why-now joins its sentences strongest signal first (by points). A long headline is cut at its last full clause, never mid-word and never with "..."; dangling words ("... for $475 million to a") are dropped. Cards say "plus 2 more", not "... and 2 more".
- Redrafted: 21 openers in all ($0.05 of Haiku).

### 78. One labeling sheet (Stage 8 feedback + Stage 9 eval)
- `tripwire labels:session` writes `data/labels/label_session_<config>.csv`: the top 20 plus 10 from ranks 26-150, shuffled, with rank and score hidden. Only about 60 firms have a live signal, so the 10 are 7 signal firms (one per score band) and 3 with no signal (scores 10, 5 and 0), so the eval sees firms the model passed over too. What the sheet hides sits in a gitignored key file next to it. Firms without a draft get one for the buyer rule's title (no Apollo), in a separate checkpoint so they never reach the exports.
- Bug: Hines (non-US watchlist) showed up in the top 20. Its research is what marks it non-US, and the sheet filtered before attaching research. Fixed by attaching research first.
- `tripwire labels:import` writes eval labels (`bronze.raw_labels`, with a tune / holdout split) and the verdicts as feedback. The split is a third holdout, shared across great / okay / poor in proportion, stable on re-import. Holdout verdicts never feed `tripwire tune`, and the eval reports holdout precision separately.

### 79. Bugs the label sheet exposed
- Reappointments counted as new leaders (Franklin BSP's CEO, Sept 2026: "reappointed ... previously served as Chief Executive Officer"). One rule now covers SEC 8-Ks, press releases, newsrooms and Clay: reappointed / re-elected / returning, or "previously served as [the Company's] <same role>". It compares the core role ("Interim CFO and Treasurer" -> CFO) and checks only sentences naming that role, so a new CFO in an 8-K that also re-elects directors still counts. `tripwire events:recheck-leaders` re-read the 1,116 stored leader events from cache and relabeled 7, carrying each verdict to every document of the same filing. One surprise: Kilroy's "new" interim CFO had held the role in 2022-2024, so Kilroy lost its leader signal (#24 to #32).
- "¬£" and "¬†" were UTF-8 read as Mac Roman: our CSVs had no byte-order mark, so Excel on a Mac guessed the encoding. People-facing CSVs now carry one, every CSV reader accepts one (the Instantly file briefly came out empty when a reader didn't), inserts turn non-breaking and thin spaces into plain spaces, imports repair mojibake, and a test fails if any output contains "¬". `tripwire db:clean-text` fixed 274 stored values.
- Why-now used raw all-caps press titles ("BRIXMOR PROPERTY GROUP & EVERVIEW PARTNERS"): a deal headline that is all caps, or has no number when its checked summary does, is replaced by the summary (7 headlines).
- Openers stated the buyer's pain as fact ("is slowing your ops crew, so is it..."). Sentence 2 must now start as a question (Is / How / What ...), can't tack one on (", and is that..."), and a yes/no question naming a strain ("already stretched") must offer the other answer. Template questions doubled (to 6-12 per pain) so ten ops/data buyers don't run out and repeat. Follow-ups state the fact with no ", which ..." commentary.
- Buyer fit: when a firm's lead deal is $1B+ or a joint venture, the buyer rule is CIO, then CFO, then Head of Investments, and business-unit titles ("VP - Retail Asset Management") are dropped. Size uses the amount that happened, not a fund's running total. A new leader read by someone else (a CFO reading about a new CEO) gets a "leader change" pain about their own team, never "the role you took over".
- Grammar: "<Firm> affiliate acquired" gets its "A" back, in facts and as a check. The sentence splitter no longer splits after "L.P.".
- Form D: one raise filed as main fund + feeder (+ offshore/parallel) now counts once: same firm, same fund name without the vehicle words, within 30 days (Heitman). Berkadia's HQ (NY) comes from a new `hq_state` override with its source (Clay).
- The follow-up picker missed new facts: the brand ("AMH") wasn't stripped as the firm's own name, and "$92.7M" didn't match "92.7". It now matches word by word.

## Stage 9: Eval, tests, CI

### 80. Eval on 30 labels, run health, CI
- `tripwire eval`: precision@5 / @25 (accept = positive) for the model vs a hiring-only ranking (fit gate x (fit + hiring points), same US-first rule), on the 10-firm holdout and on all 30, plus "as labeled" ranks.
- Honest result: precision can't separate the two. 25 of 30 labeled firms were accepted and both rankings put nearly every labeled firm in their top 25, so both score 100%. A pairwise measure uses every label: for each two firms graded differently, is the better one ranked first? Holdout: model 66% (95% CI 47-80%), hiring-only 48% (31-66%). All 30: 82% vs 76%. Leaning the model's way, not proven with 10 holdout firms. The sheet was drawn mostly from the model's own top 20, which favors the model's labeled coverage.
- Leakage note: the reappointment fix came from a holdout label. It doesn't change any precision number above (it was already ranked outside the top 25).
- `tripwire tune` on the 20 tune labels recommends raising hiring, deal and acceleration weights. Not applied: every signal type looks "accepted more" mainly because 3 of the 4 dismissed tune firms have no signal at all.
- `tripwire health`: per job-board source, the share of last run's firms still read (fail under 80% with 3+ firms); per event source, this run vs the median of the last 5 (fail at zero when the median is 3+). Exit 1 fails the daily GitHub job.
- dbt: every model has tests (account_timing added: not null, accepted values, one row per type, points within the type's weight). 98 nodes pass on an empty database, as CI runs them. pytest: 235.

## Discovery mode and lookup

### 81. Discovery: firms the universe doesn't have yet
- `tripwire discover --config X --days N`. Candidates come from SEC Form D (EDGAR full-text search for real estate words; a pooled fund must say real estate in its name, other issuers must file under a real estate industry), SEC 8-K filers whose SIC is 6798 or 6500-6599, and the PR Newswire real estate feeds (Haiku names the firm behind each headline, and the name must appear in it). GlobeNewswire and Business Wire are not read: I couldn't confirm their feed terms allow this use, so they stay off until someone does (config `discovery.wire_feeds`).
- Dedupe: a vehicle's name is reduced to its sponsor ("Heitman Core-Plus Real Estate Storage Trust-V Feeder, LP" -> heitman) by dropping legal words, vehicle words (feeder, parallel, offshore, AIV, ...), fund numbers and strategy words; a common first word keeps a second one ("bridge investment" vs "bridge industrial"). Vehicles at the same issuer street address + ZIP join one sponsor. Anything matching the universe or an earlier discovery (CIK, domain, sponsor key, name) is dropped before any Form D is read, to save requests.
- Fit: rules first (US state, offering of $10M or more, real estate industry), then Haiku classifies the firm type with a confidence. Accepted: REIT, real estate PE, real estate investment manager at 0.7+. Review queue: those types below 0.7, or "unclear". Rejected with a plain reason: brokers, title / insurance, lenders-only, not real estate, non-US. At most 50 new firms a run (largest offering first); the rest are deferred, not dropped.
- Names and domains: an 8-K filer names itself; a fund sponsor is named by its GP entity on the Form D (a company, never a person; a GP named after the fund doesn't count), else by its brand. Domains come free: Clearbit's autocomplete, then guesses (brand.com, brandcapital.com, ...), and every candidate is accepted only if the site's own homepage names the firm and talks about real estate or investing; else `needs_domain`.
- Accepted firms join the universe on every run (source `discovery`, `is_discovered`, `discovered_on`), get the normal signal stack and the same score. Discovery runs are `discovery-...` run ids so they add events on top of the daily run instead of replacing it (the latest-run logic would otherwise have wiped every other firm's events). Never Apollo for discovered firms unless `discovery.apollo_a_tier` is on (A tier only, capped). The digest gets a NEW FIRMS DISCOVERED section and `raw_daily_changes` a `discovered` row.
- Everything discovery and lookup read goes at 1 request per second per host, SEC included (a per-client rate limit; the daily run keeps SEC at 8/s).

### 82. Lookup: any company in, a verdict out
- `tripwire lookup "<company>" [--domain] [--json]`. A universe firm returns its stored score and signals. Anything else is resolved live (EDGAR's company search and submissions for CIK, SIC, state and website; free domain lookup verified on the site; careers board, Form D, 8-K, newsroom) and scored with the same dbt models in a scratch config, `<config>__lookup`, then placed against today's list. Verdict: PURSUE NOW (fits, tier A/B, a US signal), WATCH (fits, weak or no signal), NOT A FIT (broker, title, lender-only, not real estate, non-US, or the fit gate). A company that can't fit stops before any signal work. "What I couldn't check" lists every gap. Claude capped at $0.02 a lookup, no Apollo, cached 7 days.

### 83. Labels from lower ranks
- `tripwire labels:export --sample random --ranks 40-150 --n 10` writes the same blind sheet for 10 unlabeled firms from the model's ranks 40-150; `labels:import --file` reads it back (each sheet has its own key file next to it). The README now says plainly that the first 30 labels came from the model's own top 20, so precision can't separate rankings yet, and keeps the backtest as the headline.

### 84. A slow host held the discovery backfill for good
- The 90-day backfill stalled after ~25 minutes: 0% CPU, one open connection to a hosting server behind a guessed domain. httpx's 20s timeout restarts on every chunk, so a server that dribbles bytes never trips it. Every request now has a hard total limit (15s: connect, headers and body), enforced by running it on a daemon thread the caller stops waiting for; a host that times out is skipped for the rest of the run and listed (lookups: "What I couldn't check"; discovery: the run summary). Tested against a local server that sends one byte every 0.3s.
- The stalled run was stopped before saving, so it wrote nothing to the database; everything it fetched (767 SEC requests, 38 classifier batches, 48 pages) is cached, so a rerun skips straight to the domain step.

### 85. Sponsor funds found by office address; Claude calls time out
- Lookup missed Bridge Investment Group's funds: Form D search goes by the firm's name ("Bridge Investment Group Holdings"), the funds are named "Bridge ... Fund", and "Bridge" alone is too common to search. A sponsor's funds file Form Ds from its office, so a firm with an SEC address now also gets the Form Ds filed from that address: searched by the street's own name ("Sego Lily"), kept only when the filing shows the same building number and 5-digit ZIP ("111 E. Sego Lily Dr." matches "111 East Sego Lily Drive"; 112 or another ZIP doesn't). Same real estate industry check as any loose match.
- The discovery rerun hung ~50 minutes on one Claude call: the Anthropic SDK's default timeout is 10 minutes per attempt, with retries. Calls now time out at 60 seconds (2 retries), and any SDK error (timeout, overload, dropped connection) becomes an LLMError, which discovery already handles by deferring that batch to the next run.

### 86. The "hang" was SEC failing specific documents
- The 60s Claude timeout didn't fix the stalled backfill, so I traced it: no Claude calls at all, no open connections, the main thread asleep in the rate limiter. SEC's archive was answering some Form D documents with 504 Gateway Time-out (others fine). A 504 is retried with backoff, about 20 seconds a document, and was never cached, so every rerun paid it again across hundreds of documents: indistinguishable from a hang.
- A server error that survives the retries is now cached for 6 hours (even for "cache forever" documents), so a rerun skips it and a later run tries again. Discovery prints a progress line per phase and every 25 firms, so a slow phase is visible.
- The real time sink was the domain phase: 260 firms (accepted and review) with up to four guessed domains each, and a guess that doesn't exist failed DNS, which was retried three times with backoff (about 34 seconds a firm, nothing cached). Now a connection failure (DNS, refused) is never retried and its host is skipped for the rest of the run, and only accepted firms (at most 50 a run) get a domain check; the review queue doesn't need one until someone accepts it.

### 87. Discovery's first real results exposed wrong domains (and a universe gap)
- The first full backfill accepted "TA" -> target.com, "TP" -> tp-link.com, "Crest" -> crestron.com, and the signal stack then read those companies' careers pages (1,523 job postings). Cause: the brand was matched as a substring ("ta" is in almost any page) and the real estate word list had generic words (office, retail, homes). All rows from that run were deleted. Now: the brand must appear as whole words; brands of 3 letters or fewer keep their second word ("TA Realty") and never get guessed domains; an SEC filer's domain comes from its own 8-Ks first (as in the universe); a guessed site must name the brand, use two real estate investing terms including a real estate one ("investors" and "portfolio" alone fit a biotech), and be a US-style domain (not "principal.com.hk").
- Listed REITs like LXP, Urban Edge, Office Properties Income Trust and Innovative Industrial Properties showed up as "discovered". They are not excluded by the config; the universe simply misses them (no ticker in SEC's file, or a SIC code other than 6798). Discovery catching that gap is the intended behavior.

### 88. What the second label sheet (ranks 40-150) exposed
- Import: `labels:import` without `--file` re-imported the first sheet (harmless: the latest label per firm counts) and the new sheet was never read. With more than one sheet it now refuses to guess and lists them, and it warns when a sheet was already imported.
- Eval on 40 labels: precision@5/@25 unchanged (the 10 new firms rank 44-133, outside both top 25s). Pairwise, the better-graded firm ranked first: holdout (13) model 82% (70-90%) vs hiring-only 73% (60-83%); all 40: 85% (82-88%) vs 79% (76-83%).
- Single-asset vehicles were scored as firms ("JLLX Lake Howell, DST", "Glenville Apartments, L.P.") and their raises worded as "a new fund". `vehicles.py` spots DSTs, the manager / depositor / trustee entities that run one, and partnerships named after one property. Discovery rejects a sponsor made only of those, or maps a known sponsor's DST program to the sponsor (JLLX -> LaSalle, already in the universe). The Form D source words such a raise "a single-property offering" and it counts half.
- Casing: all-caps SEC names were title-cased word by word ("JLLX" -> "Jllx"). Acronyms stay: no vowels (JLLX, BXP), digits, 3 letters or fewer unless a common word (UDR, IRT; not "Sun"), or a short known list (EPR, CBRE). Mixed-case names keep their source casing.
- Lenders: Ares Commercial Real Estate and InPoint were plain "reit". The saved 10-K counts couldn't separate lenders from owners (Orion, an office owner, scored like Ares), so firms past a cheap screen get their 10-K re-read for lending language (loan originations, borrowers, loans held for investment) against owning language (tenants, occupancy, square feet): every lender 1.7+, every owner 0.66 or less on the 35 firms checked. 23 lenders tagged `commercial_mortgage` (including Arbor and Terra, which a name rule would have missed); their whole score counts half (`lender_factor` 0.5). Discovery keeps rejecting new lenders.
- Openers repeated "IC memos": the deal pain text itself said it. It no longer does; a small private sponsor (not a REIT, investment manager or listed firm, under 50 people) gets its own pain and questions about a lean team and investor updates, and a draft mentioning IC memos or a committee for one fails the checks; across a run, at most 2 openers may mention IC memos.

### 89. Main strategy, sponsor HQ, real estate arms
- Discovery accepted a venture firm, an access-fund platform and a multi-strategy family. "Village" was two firms under one key (a Georgia developer and Village Global, a venture firm): "village", "global", "capital" and "real" now keep a second word. A sponsor is real estate only if most of its Form D funds are real estate (filing industry, or a pooled fund whose name says so); one sleeve among credit and private equity goes to review, and platforms that feed investors into other managers' funds ("Access Fund") are rejected. The Form D source no longer counts a pooled fund whose name doesn't say real estate (North Haven's credit fund had been its top signal).
- Non-US means the sponsor's HQ, not the vehicle's domicile: Carlyle (DC) was rejected for a Luxembourg feeder. The classifier is told so, and a sponsor with a US filing address on any vehicle is never rejected as non-US.
- A big manager's fund shows as its real estate arm ("Fidelity Core Real Estate Fund" -> Fidelity Real Estate), the fund named in the signal. Stored as a display brand: the legal name stays the one used to search filings, so the fund's own Form Ds keep matching.
- An 8-K Item 2.01 that only points to an earlier 8-K ("As previously disclosed ...") is worded as what it reports, not the pointer. "NexPoint", "InvenTrust", "CubeSmart" and a few other brands with a capital inside the word are listed, since an all-caps SEC name can't show it.
- README eval section: 40 labels, and the Arbor trade-off (lenders at half weight pushed a lender a labeler accepted out of the top 25).
- First rerun: the non-US fix only covered the classifier. The rule step still judged the vehicle's address, so Barings (Charlotte), PGIM (Newark) and Lone Star (Dallas) stayed rejected for their Luxembourg and Cayman vehicles. The rule now reads the sponsor's HQ from the related persons' addresses on the Form D (state codes only, never names): mostly US means a US sponsor. Puerto Rico and other US territories count as US. A sponsor whose every fund is a lending, debt, credit or mortgage fund is rejected as lender-only (an "RMWC Real Estate Lending Fund" sponsor had been accepted).
- Second rerun: Barings, PGIM and Lone Star were still rejected, because their Luxembourg vehicles list only Luxembourg directors as related persons (normal for any manager's offshore fund). A filing that shows only offshore vehicles can't show where the sponsor sits, so those now go to the review queue with that reason instead of being rejected. Review firms aren't scored.
- My own rerun procedure was wrong: I cleared discovery's bronze rows but didn't rebuild dbt, so silver still listed the last run's discovered firms and each rerun skipped them as already known (Fidelity, J.P. Morgan and Cottonwood vanished; the accepted set shifted between reruns). `tripwire discover:reset` now clears discovery's rows and rebuilds dbt in one step.


## Stage 10: tripwire as a live product

### 90. Publish, snapshots, and a corrected backtest
- `tripwire publish` writes the site's tables to Supabase (companies and signals only; it refuses a payload with a people, buyer, draft or label column, or the private config's name or a draft opener anywhere in it); `--private` writes the room's tables. `snapshot:push` / `snapshot:pull` keep the database and the small caches in a private bucket, so the weekday CI run starts from the last local full run (with its hiring imports) and refreshes SEC filings and job boards on top, Claude capped at $0.10.
- Supabase's new keys (sb_secret_, sb_publishable_) are not JWTs: they go in the `apikey` header only.
- Backtest leakage: discovered firms were in the backtest universe, and they're in the universe *because* they filed recently, the very outcome measured, so the random base rate went up (lift fell to 1.41x). They're now left out. Corrected: 90 days ago the top 25 hit 44% vs about 20% for a random 25, lift 2.24x (95% interval 1.36x-3.21x); 180 days ago 52%, lift 2.53x (1.63x-3.40x).
- A failed careers-page read (a timeout, a cap hit in a lean CI run) no longer replaces a good read from the last 14 days.

### 91. US-only scoring, and what the first look at the live site caught
- Non-US signals were scoring. Prologis' strongest hiring signal was an Amsterdam role (+34.8), Hines ranked #12 on a Pan-Nordic and an Amsterdam deal, and Welltower counted a role in Ontario. The place check existed but only steered the drafts and the "pattern" bonus. Now every signal gets a `scored` flag in dbt: false when the source says non-US, or when its text names a non-US place and no US place (the same word lists as `geo.py`, generated into a dbt macro and kept in sync by a test; "Nordic" and "Scandinavia" added). Non-US signals stay on the firm page, marked "non-US, not scored". 18 of 288 signals are non-US. Hines fell to #51; the backtest is unchanged (2.24x and 2.53x) and the 40-label pairwise eval moved from 87% to 88% (held-out 85% to 89%).
- Hiring wording: support roles (accounting, tax, general IT, admin) and interns were counted as "relevant roles" in why-now text. Each role now carries its weight class; why-now says "Hiring 4 key roles and 4 interns, led by ...", leads with the strongest key role, and the site tags support roles and interns.
- Form D fund names lost their legal wrapper in headlines ("... Global-TE Feeder, L.P. raised" -> "... Global raised").
- One imported job linked to LinkedIn. The site never links there: publish swaps in the firm's own careers page (or leaves the signal off the site) and refuses any public payload with a linkedin.com link.
- The health page listed "10-K 0/50" in red under job boards. Not a failure: it is the annual-report check for firms run by an outside manager (no staff, so no job board to read). It now has its own section with the lender check.
- Unknown firm ids returned a 200 "not found" page, because Partial Prefetching sent a fallback shell before the page knew the id was wrong. The firm route sets `ensureStatic = 'navigation'`, so an unlisted id is rendered before anything is sent, and a wrong one is a real 404.
- First CI run: every step green except the health check (iCIMS 2 of 3 firms, UKG 6 of 8). No board was broken. Hines, Centerspace and Waterton block GitHub's cloud IPs at their homepage (HTTP 403), and a firm's job board was only ever found by scanning its homepage, so CI skipped them. A board read through a site scan is now saved (raw_overrides, via=scan) and read directly on later runs; if it stops working, the site is scanned as before. One local run saved 51 boards, including 5 of the 9 firms CI couldn't reach (the other 4 never had a readable board). The site kept their last good read meanwhile (14-day rule).

### 92. The Ask agent and the private room
- Ask: Claude Haiku with five lookup tools over the published data. The model names ids; the server keeps only facts whose ids a tool returned and fills in each source's link and date. First eval 12/15: answers put "I searched and found nothing" in unsourced facts, and one called Hines' unscored non-US deals "no deals". After fixes 14/15; the remaining miss ("why did Hines drop?") answers no data without naming the non-US deals, because the drop came from a rule change and the model looks for it in the daily change log. Left as a known gap, as is a 200 "not found" for unknown share links (Partial Prefetching sends the shell before the lookup).
- Private room: an unlisted slug (other slugs 404 in the proxy), a scrypt-hashed passcode, a signed 12-hour httpOnly cookie, and 5 wrong attempts per IP per hour. Private rows are read per request with the secret key, never cached. The room's Ask sees only its 25 firms and public data, and its answers are never stored or shareable. Everything that could name the pitch target lives in env vars.

### 93. Live lookups on the free worker, and proving the fixes on unseen firms
- Render's free instance (512 MB, a tenth of a CPU) fits a lookup once dbt is parsed once at boot in a subprocess and DuckDB is capped: real memory peaks near 280 MB, no OOM kills. Lookups take one to four minutes.
- Live lookups of Greystar and Bridge exposed four general problems: Workday rate-limits hard (429 on a second request within a second or two) and the reader understood one URL shape; SEC names with tags ("/ADV", "(FRPH)") and sponsors filing under longer names never matched; four newsroom "(0)" lines were zero-count filter counters reported as failures; and a result built on one source of four still showed a normal verdict.
- Proof on firms I didn't tune for: 10 untracked firms, split 5 / 5 before looking at results. Source checks on the held-out 5, on the production worker: 7/20 before, 13/20 after. The fixes also caught a false match of my own (a shortened "Harbor Group" matched a different firm) and a regression (a sponsor's CIK made a private firm look public, so its newsroom was skipped).
- Greystar then timed out: 2 s Workday spacing over a 1,343-job board, plus 100 SEC document fetches to confirm fund filings at its office address, at one request a second. Lookups now read the newest 12 Workday pages plus role searches, and confirm the newest 25 filings: 229 s on Render, under a 300 s limit.
- Workday still refuses Render's cloud IP often (0 to 1 of 3 boards per run), while GitHub's runners read all 23 tracked Workday boards. So a lookup whose board fails queues it for the next weekday run, which reads it in full.

### 94. Dashboard cleanup: names from filings, rules on firms already accepted
- Discovered firms were named from a one- or two-word sponsor key ("Cohen", "Grey", "Town") or from a vehicle's manager entity ("11North CP R1-Manager", "Griffin - Tulsa"). A firm's name now comes from its funds' legal names, up to where the fund part starts ("Cohen & Steers Income Opportunities REIT" -> "Cohen & Steers", "Town Lane Real Estate Opportunities Fund II-A" -> "Town Lane"), shown through a display override so stored signals stay attached. A one-word name with no website or filing to confirm it goes to the private review queue.
- The discovery rules now also run on firms accepted before a rule existed (`tripwire discover:rejudge`): DST and street-address vehicles (Cs1031, BXREX, "2601 Elliott Ave"), lenders ("Lenders" was missing from the lending words), farmland, and a regional fund shown as a firm (TPG Japan Realty Value II; a US sponsor's Europe feeder still counts as US). A firm that files its own 8-Ks is judged as itself, not by the DST programs filed from its office.
- Granite REIT (Toronto) was tracked because EDGAR's SIC list gives a foreign filer no state; the universe now reads the company record and leaves out foreign addresses. "MID America" and "Alexanders": SEC names drop hyphens and apostrophes, so a small table puts them back.
- The health page kept a stale "10-K 0/50" row: keyed site tables were upserted, never pruned. They now drop rows a publish no longer has.
- Scored on the same day, the top 25 is identical before and after (25/25 names, ranks and scores).
- Farmland and timber REITs (Farmland Partners, Gladstone Land, Rayonier, Weyerhaeuser) are no longer tracked: the 10-K check gained a farmland sector next to timber, and gold leaves both out (they stay in silver so discovery still knows them). They already scored 0 under the fit rule; the top 25 is identical.

### 95. Room quality pass: unique questions, follow-ups on the opener's pain, facts from the firm's signals
- Five firms shared one follow-up question: the fallback template had a single question per pain. Each pain now has several, picked so no question repeats in an export, and a room check (`room_check.py`) runs before every private publish and refuses on a repeated question.
- Follow-ups pick a fact on the opener's pain (a software hire is no fact for a CFO's reporting question), skip 10-K trivia (formation dates, deposit insurance), and may not ask about recruiting. The room check also refuses a draft that names a role or number not in that firm's signals, or calls an interim officer anything but interim.
- The plain-talk judge scored all 50 drafts; anything under 4 got a free word swap (filing words for spoken ones), then up to two targeted rewrites that must keep every number and name. The judge moves by a point between runs, so a few drafts sit at 3.
- TA Realty and Host Hotels had no buyer row (they joined the top 25 after the buyer step): they get the title their signal points to, labeled "suggested title". No Apollo credits.
- Review queue: most confident first, then the largest offering; one-word names wait behind "Show all".

