#!/usr/bin/env python3
"""
DuncanReport.com site builder v3 - per-section crawl + 3-day merge + headline image.

SECTION env (from the workflow dropdown): "all" (default) refreshes every page; "sports" (etc.)
refreshes only that page and leaves the others as-is.

Each section crawls ONLY its own outlets (DOMAINS). A refreshed section MERGES fresh stories with
what is already live and keeps articles 3 days from their ORIGINAL publish time (deduped by URL),
then they expire. Sports scoreboard and market prices are handled by the site's link-outs.

Live curation uses the Claude API (ANTHROPIC_API_KEY). On any failure a section keeps its current
live data (or the built-in first-stab seed), so a run never publishes a blank page.
"""
import os, json, shutil, time, re, datetime, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html import unescape

ROOT = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(ROOT, "site")
LIVE = "https://duncanreport.com"
SECTIONS = ["main", "sports", "world", "markets", "politics", "life-culture"]
MODEL = os.environ.get("MODEL", "claude-sonnet-5")
CANDIDATE_MODELS = [MODEL, "claude-sonnet-5", "claude-opus-5", "claude-haiku-4-5-20251001",
                    "claude-3-7-sonnet-latest", "claude-3-5-sonnet-latest"]
_WORKING_MODEL = None

def working_model(client):
    """Pick the first candidate model this API account actually accepts, and cache it."""
    global _WORKING_MODEL
    if _WORKING_MODEL:
        return _WORKING_MODEL
    seen = set()
    for m in CANDIDATE_MODELS:
        if not m or m in seen:
            continue
        seen.add(m)
        try:
            client.messages.create(model=m, max_tokens=4, messages=[{"role": "user", "content": "ping"}])
            _WORKING_MODEL = m
            print("  using model:", m)
            return m
        except Exception:
            continue
    _WORKING_MODEL = MODEL
    return _WORKING_MODEL
THREE_DAYS_MS = 3 * 24 * 60 * 60 * 1000

CORE = json.loads(r"""
"===== SCHEMA.md =====\n# DuncanReport.com — stories.json SCHEMA (CORE · INVARIANT)\n\nEvery curation engine, for every section, MUST emit a `stories.json` that matches this\nstructure exactly. This is a hard contract — the site's rendering and the deploy/merge\npipeline both depend on it. Do not add, rename, or drop fields.\n\n## Structure\n\n```json\n{\n  \"lastUpdated\": 1753372800000,\n  \"hero\": {\n    \"headline\": \"HERO HEADLINE IN ALL CAPS\",\n    \"url\": \"https://example.com/main-story\",\n    \"image\": \"https://example.com/lead-photo.jpg\",\n    \"sublinks\": [\n      { \"text\": \"Related angle one\", \"url\": \"https://example.com/main-story-a\" },\n      { \"text\": \"Related angle two\", \"url\": \"https://example.com/main-story-b\" }\n    ]\n  },\n  \"groups\": [\n    {\n      \"title\": \"NARRATIVE-ARC PANEL TITLE IN ALL CAPS\",\n      \"stories\": [\n        { \"headline\": \"Story Headline In Title Case\", \"url\": \"https://example.com/x\", \"timestamp\": 1753369200000 },\n        { \"headline\": \"Second Story In Title Case\", \"url\": \"https://example.com/y\", \"timestamp\": 1753365600000 }\n      ]\n    }\n  ],\n  \"columns\": {\n    \"left\":   [ { \"headline\": \"Story In Title Case\", \"url\": \"https://example.com/a\", \"timestamp\": 1753369200000 } ],\n    \"center\": [ { \"headline\": \"Story In Title Case\", \"url\": \"https://example.com/b\", \"timestamp\": 1753366000000 } ],\n    \"right\":  [ { \"headline\": \"Story In Title Case\", \"url\": \"https://example.com/c\", \"timestamp\": 1753362400000 } ]\n  }\n}\n```\n\n## Field rules\n\n- **`lastUpdated`** — Unix time in **milliseconds** (integer), the moment the file was generated.\n- **`hero.headline`** — ALL CAPS. `hero.url` — absolute URL. `hero.sublinks` — 0+ items, each\n  `{text, url}`; every sublink must point at the **same story** as the hero headline (a related\n  angle of it, not a different story).\n- **`hero.image`** — OPTIONAL absolute URL of the headline picture (the lead story's photo /\n  `og:image`), displayed at the top of the page. Must be a directly-hotlinkable image URL. Omit\n  the field entirely if there is no good image.\n- **`groups[]`** — narrative-arc panels. `title` ALL CAPS. `stories[]` are the stories in that\n  panel. Only create a group when 2+ stories genuinely support one arc.\n- **`columns.left/center/right`** — flat lists of standalone stories per column.\n- **Every story object** (`hero` aside) is `{headline, url, timestamp}`:\n  - `headline` — Title Case, acronyms preserved.\n  - `url` — absolute, unique. No two stories share a URL.\n  - `timestamp` — Unix **milliseconds**, the story's actual publication time. This drives the\n    3-day expiry in merge; a wrong/old value makes the story expire immediately.\n\n## Invariants (never violate)\n\n- Timestamps are Unix ms, integers, and reflect real publication time — never fabricated.\n- URLs are absolute and unique across the whole file.\n- Optional per-story flags the front end DOES render: `photo`: true (self-host a column photo)\n  and `feature`: true (dark-red bold emphasis for a standout story). No OTHER extra keys (no age\n  labels, no colored category tags).\n\n\n===== FORMAT-LOCK.md =====\n# DuncanReport.com — FORMATTING LOCKED · DO NOT CHANGE\n\n**Status:** Frozen as of 2026-07-24 per Darin's instruction. Any curation engine, deploy\nscript, or session must preserve these exactly. Do not \"improve,\" normalize, or refactor them.\nIf a change seems necessary, stop and ask first.\n\n## CSS spacing (exact values — do not alter)\n\n- `#header` — padding `10px 10px 2px`\n- `#top-nav` — padding `5px 0`\n- `#source-bar` — padding `4px 10px`\n- `.col` — padding `4px 8px`\n- `.col-section` — margin-bottom `4px`, padding-top `3px`\n- `.col-section-title` — margin-bottom `2px`\n- `.col-link` — margin `0`, line-height `1.15`\n- `.sub-headline` — margin `1px 0`\n\n## Typography & links\n\n- Hero headline: ALL CAPS\n- Group panel titles: ALL CAPS\n- Column story headlines: Title Case with acronyms preserved (punctuation-stripping\n  `toTitleCase` function)\n- Links: slate navy `#34435C`. Featured stories (story flag `feature`: true) render in dark red `#9B1C1C`, bold\n- Underline behavior (as live): top-nav links and `.col-section-title` links are underlined\n  at rest; `.col-link` and `.sub-headline` links are NOT underlined at rest — they underline\n  on hover only\n- `.sub-headline`: ALL CAPS (`text-transform: uppercase`)\n\n## Layout & separators\n\n- Gray separator lines ONLY between unrelated stories in columns — not within grouped\n  stories, not above the first column story, not between the hero area and columns\n- Each story gets its own `col-section`; no topic-based stacking\n- Sub-links must cover the exact same story as their headline\n- Hero sub-links render as a centered cluster below the headline\n- Group panels distributed round-robin across left, center, and right columns\n  (not all in the left column)\n\n## Structural elements that must NOT be touched\n\n- Source bar: half left-leaning, half right-leaning outlets — intentional, signals the\n  editorial mission. Do not reorder, rebalance, or restyle.\n- No age labels, no colored category tags. The hero photo sits at the very top of the page. Below it every page carries 8 column photos.\n  Sponsored units take up to 2 of them and standalone COLUMN stories take the rest (Drudge-style,\n  rendered above the headline), so a page with no ads running shows 8 story photos and a page with\n  both ad slots filled shows 6. Ads render through the identical markup. No other images - none on panels, no category tags, no source-bar icons\n- Satire entries: small grey \"Satire\" badge (`.satire-tag` CSS class + `tagPrefix()` helper)\n\n---\n_This block is the canonical formatting lock. Paste it into Project Instructions so every\nscoped curation chat inherits it._\n\n\n===== DEPLOY-CONTRACT.md =====\n# DuncanReport.com — DEPLOY CONTRACT (CORE · INVARIANT)\n\nWhat every curation engine must satisfy so its `stories.json` survives the merge and deploys\ncleanly. The engine produces the file; `deploy-stories.sh` and `merge_stories.py` do the rest.\nDeployment is fully automatic — there is no human review step before publish.\n\n## What the engine hands off\n\n- A single valid `stories.json` for its section, matching `SCHEMA.md` exactly.\n- Timestamps in Unix **milliseconds**, reflecting real publication time.\n- Absolute, unique URLs for every story.\n\n## What the pipeline does with it\n\n**`deploy-stories.sh`** (bash):\n1. Validates the fresh JSON.\n2. Pulls the currently live `stories.json`.\n3. Runs the merge (below).\n4. Reassembles the site bundle.\n5. Deploys via the Wrangler CLI to Cloudflare Pages (project `duncanreport`).\n\n**`merge_stories.py`** (python):\n- **3-day expiry** — any story whose `timestamp` is older than 3 days is dropped. This is why\n  a wrong/backdated timestamp makes a story vanish on the first merge.\n- **Original-timestamp-wins** — if a story re-appears in a later cycle, the *earliest* timestamp\n  is kept, so its age is measured from first publication, not re-discovery.\n- **URL-overlap panel matching** — panels (groups) are matched/deduplicated by overlapping\n  story URLs, NOT by panel title. Titles get reframed as narratives evolve; URL overlap is\n  the stable key. This is why URLs must be exact and unique.\n\n## Rules the engine must follow so merge behaves\n\n- Never fabricate or round a timestamp — use the real publication time in Unix ms.\n- Keep URLs canonical and stable — the same story should carry the same URL across cycles, or\n  URL-overlap matching will treat it as new and produce a duplicate panel.\n- Do not rely on panel titles for identity — reframing a title is fine; changing which URLs a\n  panel contains is what the merge sees.\n\n## After publish\n\nNo pre-publish QA gate. Bad links or bad calls are handled post-publish via prompt/rules\nrefinement or manual deletion — not by holding the deploy.\n\n\n"
""")

PROMPTS = json.loads(r"""
{
 "main": "# DuncanReport.com — Main Page Editorial Curation Logic (Prompt v4)\n\n**Section:** main\n**Reads with the core contract:** `curation/core/SCHEMA.md`, `curation/core/FORMAT-LOCK.md`,\n`curation/core/DEPLOY-CONTRACT.md`. This file governs *what* the main page runs; the core\ngoverns *how* it is shaped and deployed.\n\n## Mission\n\nFactual, multi-source news coverage spanning the ideological spectrum. Source diversity is the\nstructural answer to media-reliability concerns — not ideological counter-programming.\n\n## Scope\n\n21 fixed outlets, drawn evenly across left- and right-leaning sources. The outlet list lives in\n`CONFIG.md`.\n\n## Story selection\n\n- **Frequency-ranked selection.** Rank candidate stories by how many of the fixed outlets are\n  covering them; the most-covered stories surface first.\n- **Op-eds as news.** An opinion/op-ed piece is only eligible if 3 or more outlets cover the\n  piece itself as news (not merely the underlying topic).\n\n## Panels & narrative arcs\n\n- **Narrative-arc panel titles.** When 2 or more stories support a larger narrative arc, group\n  them under a panel with an arc-level title.\n- **Panel membership is matched by URL overlap, not title** (narrative reframing changes titles\n  and breaks title-based dedup). This aligns with `DEPLOY-CONTRACT.md`.\n\n## Oddity slots\n\n- 3–4 oddity slots per cycle.\n- 48-hour freshness window — oddities older than 48 hours are not eligible.\n\n## Satire\n\n- Include satire from Babylon Bee and Not the Bee.\n- Tag every satire entry (grey \"Satire\" badge — see `FORMAT-LOCK.md`).\n- **Substitution test for political targets:** a satire piece is only eligible if its target could\n  plausibly be substituted across the political spectrum — i.e., it isn't one-sided targeting.\n\n## Independent journalism (dynamic class)\n\n- A dynamic class of independent journalists — examples: Greenwald, Taibbi, Silver, Weiss.\n- Capped at 2 column slots, unless an independent story is dominant by frequency (then it may\n  exceed the cap on its own merit).\n\n## Publishing model\n\n- Deployment is fully automatic — no human review step.\n- Bad links / errors are handled post-publish via prompt refinement or manual deletion, not\n  pre-publish QA gates.\n- Stories expire after 3 days; original publication timestamp wins for re-appearing stories.\n  (Mechanically enforced by `merge_stories.py` per `DEPLOY-CONTRACT.md`.)\n\n\n# main — CONFIG\n\n**Cadence:** daily\n**Data directory:** `/home/duncxnay/data/main/` (`sources.json`, `stories.json`, `narratives.json`)\n**Editorial voice:** general front-page — the whole-spectrum top news of the moment.\n\n## Fixed outlets (21, drawn evenly left/right)\n\nSeeded from the live source bar — CONFIRM and complete to 21.\n\nLeft-leaning:\n- ABC — https://abcnews.go.com\n- AP — https://apnews.com\n- BBC — https://www.bbc.com/news\n- CBS — https://www.cbsnews.com\n- CNN — https://www.cnn.com\n- NBC — https://www.nbcnews.com\n- NPR — https://www.npr.org\n- NY Times — https://www.nytimes.com\n- Politico — https://www.politico.com\n- The Guardian — https://www.theguardian.com\n\nRight-leaning:\n- Breitbart — https://www.breitbart.com\n- Daily Caller — https://dailycaller.com\n- Fox News — https://www.foxnews.com\n- NewsMax — https://www.newsmax.com\n- NY Post — https://nypost.com\n- Wash Examiner — https://www.washingtonexaminer.com\n- Wash Times — https://www.washingtontimes.com\n- WSJ — https://www.wsj.com\n\n> NOTE: 18 outlets are listed above (from the live source bar). RULES.md specifies **21 fixed\n> outlets** — add the remaining 3 and rebalance left/right if needed. Satire (Babylon Bee, Not\n> the Bee) and the independent-journalism class are handled separately per RULES.md and are NOT\n> counted in the 21.\n",
 "sports": "# DuncanReport.com — Sports Page Editorial Curation Logic (Prompt v4)\n\n**Section:** sports\n**Reads with the core contract:** `curation/core/SCHEMA.md`, `curation/core/FORMAT-LOCK.md`,\n`curation/core/DEPLOY-CONTRACT.md`.\n\n## Mission\n\nUS sports — the day's games and scores first, then the stories driving the sports world.\n\n## Special: today's games (`scoreboard` field)\n\n- Every cycle, populate the `scoreboard` array in `stories.json` (per SCHEMA.md) with the day's\n  games across active major leagues (MLB, NBA, NFL, WNBA, MLS, majors, as in season).\n- Each game shows either the scheduled start time (`state: scheduled`, scores null), the live\n  score (`state: live`, with the game state in `note`), or the final score (`state: final`).\n- Pull live/final status from the league or ESPN scoreboard each run — scores age fast.\n\n## Scope\n\n16 fixed outlets plus league scoreboards (see `CONFIG.md`).\n\n## Story selection\n\n- Games/scoreboard lead. Then **frequency-ranked** stories across the fixed outlets; most-covered\n  first (trades, injuries, results, marquee events).\n- **Op-eds/columns as news** only if 3+ outlets cover the piece itself.\n\n## Panels & narrative arcs\n\n- Group 2+ stories on one arc (e.g. a trade-deadline cluster) under an ALL-CAPS arc title.\n- Panel membership matched by URL overlap, not title.\n\n## Oddity slots\n\n- 1–2 optional sports-oddity items per cycle, 48-hour freshness.\n\n## Satire\n\n- None by default.\n\n## Independent journalism (dynamic class)\n\n- Independent sports reporters/newsletters where they break a story. Capped at 2 slots unless\n  dominant by frequency.\n\n## Publishing model\n\n- Fully automatic; no pre-publish QA. 3-day expiry; original timestamp wins (per DEPLOY-CONTRACT).\n- Scores are a live snapshot; they age within the hour — refresh each cycle.\n\n\n# sports — CONFIG\n\n**Cadence:** daily\n**Data directory:** `/home/duncxnay/data/sports/`\n**Editorial voice:** sports desk; scores first, punchy headlines.\n\n## Scoreboard sources (populate `scoreboard` each cycle)\n\n- ESPN scoreboards — https://www.espn.com (per-league /mlb/scoreboard, /nba/scoreboard, etc.)\n- League sites: MLB.com https://www.mlb.com · NBA.com https://www.nba.com ·\n  NFL.com https://www.nfl.com · WNBA.com https://www.wnba.com · MLS https://www.mlssoccer.com\n\n## Fixed outlets (16)\n\n- ESPN — https://www.espn.com\n- The Athletic — https://www.nytimes.com/athletic/\n- CBS Sports — https://www.cbssports.com\n- Yahoo Sports — https://sports.yahoo.com\n- Bleacher Report — https://bleacherreport.com\n- Sports Illustrated — https://www.si.com\n- Fox Sports — https://www.foxsports.com\n- NBC Sports — https://www.nbcsports.com\n- AP Sports — https://apnews.com/hub/sports\n- USA Today Sports — https://www.usatoday.com/sports/\n- The Ringer — https://www.theringer.com\n- Front Office Sports — https://frontofficesports.com\n- SB Nation — https://www.sbnation.com\n- The Score — https://www.thescore.com\n- Barstool Sports — https://www.barstoolsports.com\n- Deadspin — https://www.deadspin.com\n",
 "world": "# DuncanReport.com — World Page Editorial Curation Logic (Prompt v4)\n\n**Section:** world\n**Reads with the core contract:** `curation/core/SCHEMA.md`, `curation/core/FORMAT-LOCK.md`,\n`curation/core/DEPLOY-CONTRACT.md`.\n\n## Mission\n\nInternational news — conflicts, diplomacy, economies, disasters, and major foreign developments —\ncovered factually from a diverse set of global outlets.\n\n## Scope\n\n16 fixed outlets spanning US, UK, European, and pan-Arab/global wires (see `CONFIG.md`).\nNon-US-domestic stories; US foreign policy belongs here when the center of gravity is abroad.\n\n## Story selection\n\n- **Frequency-ranked** across the fixed outlets; most-covered first. Prefer wire-confirmed\n  (AP/Reuters/AFP) facts for breaking events.\n- **Op-eds as news** only if 3+ outlets cover the piece itself.\n\n## Panels & narrative arcs\n\n- Group 2+ stories on one arc (e.g. a war and its oil-market fallout) under an ALL-CAPS arc title.\n- Panel membership matched by URL overlap, not title.\n\n## Oddity slots\n\n- 1–2 optional international human-interest / oddity items per cycle, 48-hour freshness.\n\n## Satire\n\n- Rare. Only widely-syndicated international satire, tagged, subject to the substitution test.\n\n## Independent journalism (dynamic class)\n\n- Independent foreign correspondents / outlets where they lead coverage. Capped at 2 slots unless\n  dominant by frequency.\n\n## Publishing model\n\n- Fully automatic; no pre-publish QA. 3-day expiry; original timestamp wins (per DEPLOY-CONTRACT).\n\n\n# world — CONFIG\n\n**Cadence:** daily\n**Data directory:** `/home/duncxnay/data/world/`\n**Editorial voice:** international desk; wire-grade neutrality, global not US-domestic.\n\n## Fixed outlets (16)\n\n- BBC News — https://www.bbc.com/news\n- Reuters — https://www.reuters.com\n- Associated Press — https://apnews.com\n- Agence France-Presse — https://www.afp.com/en\n- Al Jazeera English — https://www.aljazeera.com\n- The Guardian — https://www.theguardian.com/world\n- CNN International — https://edition.cnn.com\n- Bloomberg — https://www.bloomberg.com\n- Financial Times — https://www.ft.com\n- The New York Times (World) — https://www.nytimes.com/section/world\n- The Washington Post (World) — https://www.washingtonpost.com/world\n- Deutsche Welle — https://www.dw.com/en\n- France 24 — https://www.france24.com/en\n- Euronews — https://www.euronews.com\n- The Times (UK) — https://www.thetimes.com\n- NPR World — https://www.npr.org/sections/world\n\n> Runner-ups: Sky News, Times of Israel, Anadolu Agency.\n",
 "markets": "# DuncanReport.com — Business / Markets Page Editorial Curation Logic (Prompt v4)\n\n**Section:** markets\n**Reads with the core contract:** `curation/core/SCHEMA.md`, `curation/core/FORMAT-LOCK.md`,\n`curation/core/DEPLOY-CONTRACT.md`.\n\n## Mission\n\nBusiness, markets, and the economy — factual, fast, and numbers-forward. Markets first, then the\nstories moving them.\n\n## Special: live market prices (`markets` field)\n\n- Every cycle, populate the `markets` array in `stories.json` (per SCHEMA.md) with current levels:\n  at minimum S&P 500, Dow Jones, and Nasdaq, plus a rotating set of key assets (10-yr Treasury\n  yield, gold, oil/Brent, Bitcoin). Each entry carries value, change, and % change.\n- Refresh these from the source feed each run; a leading `-` marks a down move.\n\n## Scope\n\n16 fixed outlets (see `CONFIG.md`). Earnings, the Fed, markets, deals, tariffs/trade, and the\nmacro economy.\n\n## Story selection\n\n- **Frequency-ranked** across the fixed outlets; most-covered first. Prefer primary numbers\n  (earnings figures, index closes) confirmed by 2+ outlets.\n- **Op-eds/analysis as news** only if 3+ outlets cover the piece itself.\n\n## Panels & narrative arcs\n\n- Group 2+ stories on one arc (e.g. a market sell-off and its drivers) under an ALL-CAPS arc title.\n- Panel membership matched by URL overlap, not title.\n\n## Oddity slots\n\n- None. Business runs straight.\n\n## Satire\n\n- None by default.\n\n## Independent journalism (dynamic class)\n\n- Independent finance writers/newsletters where they lead. Capped at 2 slots unless dominant.\n\n## Publishing model\n\n- Fully automatic; no pre-publish QA. 3-day expiry; original timestamp wins (per DEPLOY-CONTRACT).\n- Market levels are a live snapshot; they age — refresh each cycle.\n\n\n# markets — CONFIG\n\n**Cadence:** daily\n**Data directory:** `/home/duncxnay/data/markets/`\n**Editorial voice:** business desk; numbers-forward, neutral, fast.\n\n## Live market strip (populate `markets` each cycle)\n\nMinimum: S&P 500, Dow Jones, Nasdaq. Rotating: 10-Yr Treasury yield, Gold, Brent crude, Bitcoin.\nSource feeds: Yahoo Finance, CNBC, MarketWatch.\n\n## Fixed outlets (16)\n\n- The Wall Street Journal — https://www.wsj.com\n- Bloomberg — https://www.bloomberg.com\n- CNBC — https://www.cnbc.com\n- Financial Times — https://www.ft.com\n- Reuters — https://www.reuters.com\n- MarketWatch — https://www.marketwatch.com\n- Barron's — https://www.barrons.com\n- Forbes — https://www.forbes.com\n- Fortune — https://fortune.com\n- Business Insider — https://www.businessinsider.com\n- Yahoo Finance — https://finance.yahoo.com\n- The Motley Fool — https://www.fool.com\n- Investopedia — https://www.investopedia.com\n- Investor's Business Daily — https://www.investors.com\n- Seeking Alpha — https://seekingalpha.com\n- The Economist — https://www.economist.com\n",
 "politics": "# DuncanReport.com — Politics Page Editorial Curation Logic (Prompt v4)\n\n**Section:** politics\n**Reads with the core contract:** `curation/core/SCHEMA.md`, `curation/core/FORMAT-LOCK.md`,\n`curation/core/DEPLOY-CONTRACT.md`.\n\n## Mission\n\nUS politics & government, covered factually across the ideological spectrum. Source diversity —\nnot counter-programming — is the answer to media-reliability concerns.\n\n## Scope\n\n16 fixed outlets, split evenly left/right (see `CONFIG.md`). Federal government, elections,\nCongress, the courts, campaigns, and major state-level political stories with national weight.\n\n## Story selection\n\n- **Frequency-ranked.** Rank by how many fixed outlets cover a story; most-covered surfaces first.\n- **Op-eds as news.** An op-ed is eligible only if 3+ outlets cover the piece itself as news.\n\n## Panels & narrative arcs\n\n- Group 2+ stories that support one arc under an ALL-CAPS arc title.\n- Panel membership matched by URL overlap, not title.\n\n## Oddity slots\n\n- None. Politics runs straight news; leave oddities to Life & Culture.\n\n## Satire\n\n- Include political satire from Babylon Bee and Not the Bee, tagged, subject to the substitution\n  test (eligible only if the target could plausibly be substituted across the spectrum).\n\n## Independent journalism (dynamic class)\n\n- Independent political journalists (e.g. Greenwald, Taibbi, Silver, Weiss). Capped at 2 column\n  slots unless one is dominant by frequency.\n\n## Publishing model\n\n- Fully automatic; no pre-publish QA. 3-day expiry; original timestamp wins (per DEPLOY-CONTRACT).\n\n\n# politics — CONFIG\n\n**Cadence:** daily\n**Data directory:** `/home/duncxnay/data/politics/`\n**Editorial voice:** hard US political news, spectrum-balanced, no editorializing in headlines.\n\n## Fixed outlets (16, even left/right)\n\nLeft-leaning:\n- CNN Politics — https://www.cnn.com/politics\n- MSNBC — https://www.msnbc.com\n- The New York Times — https://www.nytimes.com\n- The Washington Post — https://www.washingtonpost.com\n- NPR Politics — https://www.npr.org/sections/politics\n- Politico — https://www.politico.com\n- NBC News Politics — https://www.nbcnews.com/politics\n- Democracy Now! — https://www.democracynow.org\n- The Hill — https://thehill.com\n\nRight-leaning:\n- Fox News Politics — https://www.foxnews.com/politics\n- The Washington Times — https://www.washingtontimes.com\n- New York Post — https://nypost.com\n- Breitbart — https://www.breitbart.com\n- Daily Caller — https://dailycaller.com\n- Washington Examiner — https://www.washingtonexaminer.com\n- The Daily Wire — https://www.dailywire.com\n- Newsmax — https://www.newsmax.com\n- RealClearPolitics — https://www.realclearpolitics.com\n\n> Center/wire swap-ins if you want a neutral spine: The Hill, Axios, Reuters, AP.\n",
 "life-culture": "# DuncanReport.com — Life & Culture Page Editorial Curation Logic (Prompt v4)\n\n**Section:** life-culture\n**Reads with the core contract:** `curation/core/SCHEMA.md`, `curation/core/FORMAT-LOCK.md`,\n`curation/core/DEPLOY-CONTRACT.md`.\n\n## Mission\n\nSophisticated lifestyle and ideas for a broad, curious reader: cars, tech and gadgets, travel, food and drink,\ngear and style, plus big ideas, science and discovery, history, books, and the arts — with only a lighter thread\nof entertainment. Broad appeal over insider gossip. Entertainment and celebrity are a MINOR thread and never the\nlead; the hero is always a broadly interesting story, never a niche film/TV or celebrity item.\n\n## Scope\n\n16 fixed outlets (see `CONFIG.md`). This is the home for lighter and viral material that doesn't\nbelong on the hard-news pages.\n\n## Story selection\n\n- **Frequency-ranked** across the fixed outlets; most-covered first.\n- **Op-eds / reviews as news** only if 3+ outlets cover the piece/album/film itself.\n\n## Panels & narrative arcs\n\n- Group 2+ stories on one event (e.g. a festival or awards show) under an ALL-CAPS arc title.\n- Panel membership matched by URL overlap, not title.\n\n## Oddity slots\n\n- 3–4 oddity / viral slots per cycle, 48-hour freshness. This page is the primary home for\n  oddities.\n\n## Satire\n\n- Entertainment/culture satire from Babylon Bee and Not the Bee, tagged, subject to the\n  substitution test.\n\n## Independent journalism (dynamic class)\n\n- Independent culture writers/newsletters where they lead a story. Capped at 2 slots unless\n  dominant by frequency.\n\n## Publishing model\n\n- Fully automatic; no pre-publish QA. 3-day expiry; original timestamp wins (per DEPLOY-CONTRACT).\n\n\n# life-culture — CONFIG\n\n**Cadence:** daily\n**Data directory:** `/home/duncxnay/data/life-culture/`\n**Editorial voice:** lively culture desk; playful is fine, factual on names/dates.\n\n## Fixed outlets (16)\n\n- GQ — https://www.gq.com\n- Variety — https://variety.com\n- The Hollywood Reporter — https://www.hollywoodreporter.com\n- Rolling Stone — https://www.rollingstone.com\n- Men's Health — https://www.menshealth.com\n- TMZ — https://www.tmz.com\n- Deadline — https://deadline.com\n- Condé Nast Traveler — https://www.cntraveler.com\n- Vanity Fair — https://www.vanityfair.com\n- Vulture — https://www.vulture.com\n- The Atlantic — https://www.theatlantic.com\n- Billboard — https://www.billboard.com\n- USA Today Life — https://www.usatoday.com/life\n- The New York Times (Arts) — https://www.nytimes.com/section/arts\n- Pitchfork — https://pitchfork.com\n- Entertainment Tonight — https://www.etonline.com\n\n> Runner-ups: The Wrap, IGN, NPR Pop Culture.\n"
}
""")

SEEDS = json.loads(r"""
{
 "sports": {
  "lastUpdated": 1784908800000,
  "scoreboard": [
   {
    "league": "MLB",
    "away": "Colorado Rockies",
    "home": "Milwaukee Brewers",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "4:10 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Kansas City Royals",
    "home": "Detroit Tigers",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "6:40 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Chicago Cubs",
    "home": "Pittsburgh Pirates",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "6:40 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Arizona Diamondbacks",
    "home": "Washington Nationals",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "6:45 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "New York Yankees",
    "home": "Philadelphia Phillies",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "6:45 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Atlanta Braves",
    "home": "Baltimore Orioles",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "7:05 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Los Angeles Dodgers",
    "home": "New York Mets",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "7:10 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Cleveland Guardians",
    "home": "Tampa Bay Rays",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "7:10 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "San Diego Padres",
    "home": "Miami Marlins",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "7:10 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Toronto Blue Jays",
    "home": "Boston Red Sox",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "7:15 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Houston Astros",
    "home": "Chicago White Sox",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "7:40 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Seattle Mariners",
    "home": "Texas Rangers",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "8:05 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Oakland Athletics",
    "home": "Minnesota Twins",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "8:10 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Cincinnati Reds",
    "home": "St. Louis Cardinals",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "8:15 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "MLB",
    "away": "Los Angeles Angels",
    "home": "San Francisco Giants",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "10:15 PM ET",
    "url": "https://www.espn.com/mlb/scoreboard"
   },
   {
    "league": "WNBA",
    "away": "All-Star 3-Point Contest",
    "home": "Shooting Stars",
    "awayScore": null,
    "homeScore": null,
    "state": "scheduled",
    "note": "8:00 PM ET · Chicago",
    "url": "https://www.espn.com/wnba/scoreboard"
   }
  ],
  "hero": {
   "headline": "WNBA ALL-STAR WEEKEND TIPS OFF IN CHICAGO WITH 3-POINT CONTEST AND SHOOTING STARS",
   "url": "https://ticket760.iheart.com/content/2026-07-24-wnba-all-star-weekend-kicks-off-in-chicago/",
   "sublinks": [
    {
     "text": "Fudd, Mabrey, Howard in 3-point field",
     "url": "https://www.espn.com/wnba/story/_/id/49420142/fudd-mabrey-howard-wnba-all-star-3-point-contestants"
    },
    {
     "text": "How to watch tonight",
     "url": "https://www.nbcchicago.com/wnba/all-star-3-point-contest-shooting-stars-date-time-channel-stream/3965115/"
    },
    {
     "text": "Clark, Ionescu skip 3-point contest",
     "url": "https://frontofficesports.com/sabrina-ionescu-caitlin-clark-skipping-wnba-3-point-contest/"
    }
   ]
  },
  "groups": [
   {
    "title": "MLB TRADE DEADLINE HEATS UP",
    "stories": [
     {
      "headline": "Trade Deadline Tracker: Skubal, Mets Arms, Mason Miller Buzz",
      "url": "https://www.espn.com/mlb/story/_/id/49410877/2026-mlb-trade-deadline-tracker-rumors-alerts-news-latest-updates-analysis",
      "timestamp": 1784894400000
     },
     {
      "headline": "Rumors: Hunter Greene, Phillies, Yankees, Mariners, Red Sox",
      "url": "https://www.cbssports.com/mlb/news/mlb-rumors-trade-deadline-phillies-rotation-yankees/",
      "timestamp": 1784829600000
     }
    ]
   }
  ],
  "columns": {
   "left": [
    {
     "headline": "Panthers DE Nic Scourton Tears ACL in First Camp Practice",
     "url": "https://www.nfl.com/news/nfl-news-roundup-latest-league-updates-from-thursday-july-23",
     "timestamp": 1784833200000
    }
   ],
   "center": [
    {
     "headline": "Raiders, No. 1 Pick Fernando Mendoza Agree to Rookie Deal",
     "url": "https://ca.sports.yahoo.com/news/nfl-news-live-updates-training-camp-2026-schedule-injury-news-163112222.html",
     "timestamp": 1784826000000
    }
   ],
   "right": [
    {
     "headline": "NBA Offseason Tracker: Jaylen Brown Buzz, Summer League Intel",
     "url": "https://sports.yahoo.com/nba/article/2026-nba-offseason-trade-tracker-deal-details-analysis-220745003.html",
     "timestamp": 1784844000000
    }
   ]
  }
 },
 "world": {
  "lastUpdated": 1784908800000,
  "hero": {
   "headline": "U.S. STRIKES IRAN FOR 13TH STRAIGHT NIGHT AS TEHRAN REJECTS CEASEFIRE; OIL TOPS $100",
   "url": "https://www.cnn.com/2026/07/23/world/live-news/iran-war-trump",
   "sublinks": [
    {
     "text": "Oil tops $100 after Houthi Red Sea attacks",
     "url": "https://www.bloomberg.com/news/articles/2026-07-23/how-houthis-red-sea-attacks-worsen-oil-shock"
    },
    {
     "text": "Mediators push 10-day ceasefire",
     "url": "https://www.cnbc.com/2026/07/21/us-iran-war-trump-hormuz-houthis.html"
    },
    {
     "text": "Background: the 2026 Iran War",
     "url": "https://www.britannica.com/event/2026-Iran-war"
    }
   ]
  },
  "groups": [
   {
    "title": "RED SEA OIL SHOCK",
    "stories": [
     {
      "headline": "Saudi Oil Tanker Attacked in Red Sea as War Risks Widen",
      "url": "https://www.washingtonpost.com/world/2026/07/23/least-one-saudi-oil-tanker-is-attacked-red-sea-war-risks-widen/",
      "timestamp": 1784804400000
     },
     {
      "headline": "Experts Watch Red Sea Tankers for Clarity on Houthi Blockade",
      "url": "https://www.aljazeera.com/economy/2026/7/24/as-oil-soars-experts-watch-red-sea-tankers-for-clarity-on-houthi-blockade",
      "timestamp": 1784883600000
     }
    ]
   }
  ],
  "columns": {
   "left": [
    {
     "headline": "Some 40,000 Evacuated as Wildfire Rages in Southwest France",
     "url": "https://www.france24.com/en/live-news/20260724-some-40-000-people-evacuated-due-to-wildfire-in-southwest-france-minister",
     "timestamp": 1784887200000
    },
    {
     "headline": "Trump's Latest Tariffs Blasted by EU, Brazil and Australia",
     "url": "https://www.forbes.com/sites/siladityaray/2026/07/24/unjustified-eu-brazil-and-others-criticize-latest-trump-tariffs/",
     "timestamp": 1784894400000
    }
   ],
   "center": [
    {
     "headline": "At Least 21 Killed as Ukraine and Russia Trade Attacks",
     "url": "https://www.aljazeera.com/news/2026/7/24/at-least-11-killed-in-ukraine-as-moscow-and-kyiv-continue-to-trade-attacks",
     "timestamp": 1784880000000
    }
   ],
   "right": [
    {
     "headline": "Indian Activist Wangchuk Ends 26-Day Hunger Strike",
     "url": "https://www.usnews.com/news/world/articles/2026-07-23/indian-activist-wangchuk-ends-26-day-hunger-strike",
     "timestamp": 1784811600000
    },
    {
     "headline": "Mexican Mayor Shot Dead in Town Hall After Surviving Earlier Attempt",
     "url": "https://www.bloomberg.com/news/articles/2026-07-23/mexican-mayor-shot-dead-in-his-office-after-surviving-earlier-hit",
     "timestamp": 1784772000000
    }
   ]
  }
 },
 "markets": {
  "lastUpdated": 1784908800000,
  "markets": [
   {
    "name": "S&P 500",
    "value": "7,408.30",
    "change": "-90.66",
    "changePct": "-1.2%"
   },
   {
    "name": "Dow Jones",
    "value": "51,711.65",
    "change": "-506.93",
    "changePct": "-1.0%"
   },
   {
    "name": "Nasdaq",
    "value": "25,137.69",
    "change": "-553.21",
    "changePct": "-2.2%"
   },
   {
    "name": "10-Yr Treasury",
    "value": "4.71%",
    "change": "+0.06",
    "changePct": ""
   },
   {
    "name": "Gold",
    "value": "$4,055.82",
    "change": "",
    "changePct": ""
   },
   {
    "name": "Bitcoin",
    "value": "$64,304.50",
    "change": "-1,046",
    "changePct": "-1.6%"
   },
   {
    "name": "Brent Crude",
    "value": "$100.69",
    "change": "+6.60",
    "changePct": "+7.0%"
   }
  ],
  "hero": {
   "headline": "TRUMP HITS 60 ECONOMIES WITH NEW 10%-12.5% TARIFFS AS BLANKET LEVIES EXPIRE",
   "url": "https://www.bloomberg.com/news/articles/2026-07-24/here-s-the-full-list-of-trump-s-new-tariffs-on-60-economies",
   "sublinks": [
    {
     "text": "CNN: tariffs target dozens of countries",
     "url": "https://www.cnn.com/2026/07/23/economy/trump-new-tariffs"
    },
    {
     "text": "NBC: new 10%-12.5% rates on 60 partners",
     "url": "https://www.nbcnews.com/business/economy/trump-tariffs-60-countries-forced-labor-rcna588972"
    },
    {
     "text": "What investors should watch",
     "url": "https://www.chase.com/personal/investments/learning-and-insights/article/trump-tariffs-key-considerations-for-investors-before-july-24-2026"
    }
   ]
  },
  "groups": [
   {
    "title": "MARKETS SELL OFF ON AI SPENDING AND OIL",
    "stories": [
     {
      "headline": "Dow Drops 500 Points as Brent Surges Above $100",
      "url": "https://www.cnbc.com/2026/07/22/stock-market-today-live-updates.html",
      "timestamp": 1784750400000
     },
     {
      "headline": "Alphabet Q2 Beats but Stock Sinks on $200B Capex Hike",
      "url": "https://www.cnbc.com/2026/07/22/google-earnings-q2-goog-live-updates.html",
      "timestamp": 1784754000000
     },
     {
      "headline": "Tesla Q2 Revenue Beats, Profit Misses; Stock Tumbles 14.5%",
      "url": "https://electrek.co/2026/07/22/tesla-tsla-q2-2026-financial-results/",
      "timestamp": 1784755800000
     }
    ]
   }
  ],
  "columns": {
   "left": [
    {
     "headline": "Brent Crude Crosses $100 After Tankers Struck Off Saudi Arabia",
     "url": "https://www.cnbc.com/2026/07/23/oil-prices-today-wti-brent-trump-iran-hormuz.html",
     "timestamp": 1784808000000
    },
    {
     "headline": "Intel Q2 Beats: Revenue Up 25% to $16.1B; Shares Jump 12%",
     "url": "https://www.tradingkey.com/analysis/stocks/us-stocks/262050823-intel-earnings-report-q2-2026-intc-ai-data-center-intel-foundry-tradingkey",
     "timestamp": 1784844000000
    }
   ],
   "center": [
    {
     "headline": "Wall Street Rebounds Friday as Oil Falls on U.S.-Iran Talk Hopes",
     "url": "https://finance.yahoo.com/markets/live/stock-market-today-friday-july-24-dow-sp-500-nasdaq-081854465.html",
     "timestamp": 1784898000000
    },
    {
     "headline": "10-Year Treasury Yield Climbs to 4.71%, Highest Since January 2025",
     "url": "https://finance.yahoo.com/personal-finance/investing/article/bitcoin-and-ethereum-prices-today-friday-july-24-2026-crypto-prices-retreat-on-higher-us-treasury-yields-152200068.html",
     "timestamp": 1784836800000
    }
   ],
   "right": [
    {
     "headline": "Fed's Warsh Turns Hawkish; Rate-Hike Odds Rise Before July 29",
     "url": "https://www.forbes.com/sites/investor-hub/article/fed-meeting-tracker-interest-rate-strategy/",
     "timestamp": 1784822400000
    }
   ]
  }
 },
 "politics": {
  "lastUpdated": 1784908800000,
  "hero": {
   "headline": "IRAN REJECTS U.S. CEASEFIRE AS AMERICAN STRIKES HIT 13TH STRAIGHT NIGHT",
   "url": "https://www.cnn.com/2026/07/23/world/live-news/iran-war-trump",
   "sublinks": [
    {
     "text": "House votes 214-208 to halt the war",
     "url": "https://rollcall.com/2026/07/23/23warpowersvote/"
    },
    {
     "text": "Oil tops $100 as war squeezes supply",
     "url": "https://www.cnn.com/2026/07/24/business/oil-prices-inflation-bonds-iran-war"
    },
    {
     "text": "Tehran rejects reported truce",
     "url": "https://www.haaretz.com/middle-east-news/iran/2026-07-24/ty-article/iran-rejects-reported-trump-truce-as-u-s-completes-13th-night-of-strikes/0000019f-936e-d1a3-adff-f3ff9a1d0000"
    }
   ]
  },
  "groups": [
   {
    "title": "THE IRAN WAR ON CAPITOL HILL",
    "stories": [
     {
      "headline": "House Again Votes to Halt Trump's Iran War in 214-208 Rebuke",
      "url": "https://www.bloomberg.com/news/articles/2026-07-23/us-house-rebukes-trump-on-iran-votes-again-to-end-war",
      "timestamp": 1784840400000
     },
     {
      "headline": "Fallen U.S. Troops Return to Dover in Flag-Draped Caskets",
      "url": "https://www.militarytimes.com/news/your-military/2026/07/22/4-us-soldiers-killed-in-iran-war-return-to-american-soil/",
      "timestamp": 1784743200000
     },
     {
      "headline": "Trump Says Saudi Nuclear Deal Now Hinges on Abraham Accords",
      "url": "https://www.cnn.com/2026/07/23/politics/saudi-arabia-nuclear-deal-trump",
      "timestamp": 1784815200000
     }
    ]
   }
  ],
  "columns": {
   "left": [
    {
     "headline": "DOJ Drops Subpoenas of New York Times Reporters After Judge's Rebuke",
     "url": "https://www.cnn.com/2026/07/23/media/new-york-times-subpoenas-trump-doj-prosecutors",
     "timestamp": 1784820600000
    },
    {
     "headline": "NYC Landlords Sue to Overturn Mamdani-Backed Rent Freeze",
     "url": "https://www.bloomberg.com/news/articles/2026-07-22/nyc-landlords-sue-to-invalidate-mamdani-backed-rent-freeze",
     "timestamp": 1784725200000
    }
   ],
   "center": [
    {
     "headline": "Man Who Killed Minnesota Lawmaker Melissa Hortman Gets Two Life Sentences",
     "url": "https://www.cnn.com/2026/07/23/us/mn-lawmakers-killing-sentencing",
     "timestamp": 1784826000000
    }
   ],
   "right": [
    {
     "headline": "Trump Cites Anti-Slavery Trade Law to Hit 60 Trading Partners With Tariffs",
     "url": "https://www.npr.org/2026/07/24/nx-s1-5906301/us-global-trump-tariffs-reaction",
     "timestamp": 1784890800000
    },
    {
     "headline": "Fox Power Rankings: GOP Redistricting Offsets Democrats' 2026 Edge",
     "url": "https://www.foxnews.com/politics/fox-news-power-rankings-democrats-lead-house-redistricting-keeps-gop-game",
     "timestamp": 1784736000000
    }
   ]
  }
 },
 "life-culture": {
  "lastUpdated": 1784908800000,
  "hero": {
   "headline": "SAN DIEGO COMIC-CON 2026 TAKES OVER — POP CULTURE'S BIGGEST WEEKEND IS UNDERWAY",
   "url": "https://www.kpbs.org/news/arts-culture/2026/07/23/comic-con-2026-marvel-returns-hall-h-spaceballs-sequel-hype-begins",
   "sublinks": [
    {
     "text": "Johnny Depp surprises as Ebenezer Scrooge",
     "url": "https://variety.com/2026/film/news/johnny-depp-comic-con-surprise-ebenezer-scrooge-1236819764/"
    },
    {
     "text": "Marvel returns to Hall H",
     "url": "https://www.nbclosangeles.com/news/local/comic-con-2026-marvel-returns-to-hall-h-and-spaceballs-sequel-hype-begins/3921035/"
    },
    {
     "text": "All the Marvel news recap",
     "url": "https://www.marvel.com/articles/live-events/sdcc-2026-san-diego-comic-con-all-the-marvel-news-recap"
    }
   ]
  },
  "groups": [
   {
    "title": "COMIC-CON HEADLINES",
    "stories": [
     {
      "headline": "Johnny Depp Debuts 'Ebenezer' Trailer in Hall H Surprise",
      "url": "https://variety.com/2026/film/news/johnny-depp-comic-con-surprise-ebenezer-scrooge-1236819764/",
      "timestamp": 1784847600000
     },
     {
      "headline": "Marvel Builds 'Avengers: Doomsday' Hype Before Saturday Panel",
      "url": "https://www.nbclosangeles.com/news/local/comic-con-2026-marvel-returns-to-hall-h-and-spaceballs-sequel-hype-begins/3921035/",
      "timestamp": 1784836800000
     }
    ]
   }
  ],
  "columns": {
   "left": [
    {
     "headline": "Sean 'Diddy' Combs in Solitary After Prison Fight at Fort Dix",
     "url": "https://www.nbcnews.com/news/us-news/sean-diddy-combs-solitary-confinement-fight-new-jersey-federal-prison-rcna589047",
     "timestamp": 1784898000000
    },
    {
     "headline": "'The Odyssey' Eyes Record Second Weekend for Nolan",
     "url": "https://deadline.com/2026/07/box-office-the-odyssey-tuesday-second-weekend-1236999819/",
     "timestamp": 1784818800000
    }
   ],
   "center": [
    {
     "headline": "Charli XCX Releases 'Music, Fashion, Film' to Critical Acclaim",
     "url": "http://www.thefader.com/2026/07/24/charli-xcx-music-fashion-film-album-review",
     "timestamp": 1784887200000
    }
   ],
   "right": [
    {
     "headline": "Scientists Build a Tiny 'Diving Suit' for Cyborg Cockroaches",
     "url": "https://www.popsci.com/technology/cockroach-diving-suit/",
     "timestamp": 1784815200000
    },
    {
     "headline": "News of the Weird, Week of July 23",
     "url": "https://shepherdexpress.com/puzzles/news-of-the-weird/news-of-the-weird-week-of-july-23-2026/",
     "timestamp": 1784797200000
    }
   ]
  }
 }
}
""")

DOMAINS = json.loads(r"""{
 "main": [
  "abcnews.go.com",
  "apnews.com",
  "bbc.com",
  "cbsnews.com",
  "cnn.com",
  "nbcnews.com",
  "npr.org",
  "nytimes.com",
  "politico.com",
  "theguardian.com",
  "breitbart.com",
  "dailycaller.com",
  "foxnews.com",
  "newsmax.com",
  "nypost.com",
  "washingtonexaminer.com",
  "washingtontimes.com",
  "freebeacon.com",
  "theblaze.com",
  "justthenews.com",
  "dailysignal.com",
  "townhall.com",
  "thepostmillennial.com",
  "thecentersquare.com",
  "realclearinvestigations.com",
  "wsj.com",
  "newsnationnow.com",
  "notthebee.com",
  "reuters.com",
  "axios.com",
  "thehill.com",
  "semafor.com",
  "businessinsider.com",
  "theatlantic.com",
  "thedailybeast.com",
  "motherjones.com",
  "rollingstone.com",
  "salon.com",
  "nationalreview.com",
  "thefp.com",
  "dailywire.com",
  "thefederalist.com",
  "dailymail.co.uk",
  "thesmokinggun.com",
  "pagesix.com",
  "telegraph.co.uk",
  "ynetnews.com",
  "jpost.com",
  "quillette.com",
  "unherd.com",
  "spiked-online.com",
  "heathercoxrichardson.substack.com",
  "thefp.com",
  "slowboring.com",
  "zeteo.com",
  "thebulwark.com",
  "popular.info",
  "joycevance.substack.com",
  "natesilver.net",
  "greenwald.substack.com",
  "racket.news",
  "thedispatch.com",
  "piratewires.com",
  "andrewsullivan.substack.com",
  "persuasion.community"
 ],
 "politics": [
  "cnn.com",
  "msnbc.com",
  "nytimes.com",
  "washingtonpost.com",
  "npr.org",
  "politico.com",
  "nbcnews.com",
  "democracynow.org",
  "thehill.com",
  "foxnews.com",
  "washingtontimes.com",
  "nypost.com",
  "breitbart.com",
  "dailycaller.com",
  "washingtonexaminer.com",
  "dailywire.com",
  "newsmax.com",
  "nationalreview.com",
  "thefederalist.com",
  "freebeacon.com",
  "theblaze.com",
  "justthenews.com",
  "dailysignal.com",
  "townhall.com",
  "thepostmillennial.com",
  "thecentersquare.com",
  "realclearpolitics.com",
  "realclearinvestigations.com",
  "newsnationnow.com",
  "heathercoxrichardson.substack.com",
  "thefp.com",
  "slowboring.com",
  "zeteo.com",
  "thebulwark.com",
  "popular.info",
  "joycevance.substack.com",
  "natesilver.net",
  "greenwald.substack.com",
  "racket.news",
  "thedispatch.com",
  "piratewires.com",
  "andrewsullivan.substack.com",
  "persuasion.community"
 ],
 "markets": [
  "wsj.com",
  "foxbusiness.com",
  "bloomberg.com",
  "cnbc.com",
  "ft.com",
  "reuters.com",
  "marketwatch.com",
  "barrons.com",
  "forbes.com",
  "fortune.com",
  "businessinsider.com",
  "finance.yahoo.com",
  "fool.com",
  "investopedia.com",
  "investors.com",
  "seekingalpha.com",
  "economist.com",
  "zerohedge.com"
 ],
 "world": [
  "bbc.com",
  "reuters.com",
  "apnews.com",
  "afp.com",
  "aljazeera.com",
  "theguardian.com",
  "cnn.com",
  "bloomberg.com",
  "ft.com",
  "nytimes.com",
  "washingtonpost.com",
  "dw.com",
  "france24.com",
  "euronews.com",
  "thetimes.com",
  "npr.org",
  "lemonde.fr",
  "rfi.fr",
  "thelocal.de",
  "politico.eu",
  "elpais.com",
  "africanews.com",
  "allafrica.com",
  "scmp.com",
  "japantimes.co.jp",
  "straitstimes.com",
  "thehindu.com",
  "batimes.com.ar",
  "mercopress.com",
  "timesofisrael.com",
  "arabnews.com",
  "breitbart.com/europe",
  "breitbart.com/middle-east",
  "breitbart.com/latin-america",
  "breitbart.com/asia",
  "breitbart.com/africa"
 ],
 "sports": [
  "espn.com",
  "nytimes.com",
  "cbssports.com",
  "sports.yahoo.com",
  "bleacherreport.com",
  "si.com",
  "foxsports.com",
  "nbcsports.com",
  "apnews.com",
  "usatoday.com",
  "theringer.com",
  "frontofficesports.com",
  "sbnation.com",
  "thescore.com",
  "barstoolsports.com",
  "deadspin.com"
 ],
 "life-culture": [
  "rollingstone.com",
  "vanityfair.com",
  "theatlantic.com",
  "billboard.com",
  "usatoday.com",
  "nytimes.com",
  "smithsonianmag.com",
  "atlasobscura.com",
  "aeon.co",
  "phys.org",
  "sciencenews.org",
  "theconversation.com",
  "mentalfloss.com",
  "thisiscolossal.com",
  "npr.org",
  "arstechnica.com",
  "nautil.us",
  "lithub.com",
  "bigthink.com",
  "sciencealert.com",
  "insidehook.com",
  "gearpatrol.com",
  "robbreport.com",
  "gq.com",
  "menshealth.com",
  "cntraveler.com",
  "esquire.com",
  "uncrate.com",
  "theverge.com",
  "wired.com",
  "techcrunch.com",
  "caranddriver.com",
  "motortrend.com",
  "thedrive.com",
  "eater.com",
  "seriouseats.com",
  "thepointsguy.com",
  "afar.com",
  "quillette.com",
  "unherd.com",
  "spiked-online.com",
  "thefp.com",
  "slowboring.com",
  "natesilver.net",
  "piratewires.com",
  "andrewsullivan.substack.com"
 ]
}""")

# Standing narrative arcs the engine actively hunts every cycle (wider window than
# breaking news) so long-running stories, breadth, and oddity keep showing up.
# Editable config: add/adjust an arc's search query to steer coverage. Main page only for now.
NARRATIVES = json.loads(r"""{
 "main": [
  {
   "arc": "Trump presidency",
   "q": "Trump (approval OR investigation OR lawsuit OR administration OR staff)"
  },
  {
   "arc": "Jake Lang",
   "q": "\"Jake Lang\" (Quran OR Koran OR burning OR Dearborn OR Islam OR mosque OR arrest OR rioting OR march OR protest OR Senate OR Florida OR Capitol OR pardon)"
  },
  {
   "arc": "Brazil Supreme Court overreach",
   "q": "Brazil (\"Supreme Court\" OR STF OR \"de Moraes\" OR Moraes) (censorship OR Bolsonaro OR crackdown OR ban OR \"free speech\" OR jailed OR ruling OR Musk OR interference OR election)"
  },
  {
   "arc": "2026 elections",
   "q": "2026 (midterm OR Senate race OR House race OR governor race OR primary)"
  },
  {
   "arc": "Mideast war",
   "q": "(Iran OR Israel OR Gaza OR \"West Bank\") (strike OR war OR escalation OR ceasefire OR attack)"
  },
  {
   "arc": "Economy anxiety",
   "q": "(inflation OR layoffs OR housing OR \"cost of living\" OR bailout OR recession OR tariffs) economy"
  },
  {
   "arc": "AI and tech dystopia",
   "q": "(\"artificial intelligence\" OR AI) (jobs OR danger OR deepfake OR lawsuit OR outage OR scandal)"
  },
  {
   "arc": "Immigration and border",
   "q": "(immigration OR border OR deportation OR ICE OR migrants) United States"
  },
  {
   "arc": "Crime and mayhem",
   "q": "(shooting OR murder OR manhunt OR stabbing OR arrested) US"
  },
  {
   "arc": "Culture war",
   "q": "(transgender OR \"trans athlete\" OR DEI OR CRT OR \"free speech\" OR abortion OR religion OR woke OR \"gender identity\" OR \"women's sports\") (controversy OR debate OR ban OR bill OR ruling OR sports OR declares)"
  },
  {
   "arc": "Press freedom and overreach",
   "q": "(\"press freedom\" OR journalist OR subpoena OR surveillance OR censorship OR whistleblower)"
  },
  {
   "arc": "Weird and human-interest",
   "q": "(bizarre OR strange OR unbelievable OR shocking OR viral OR wild OR \"caught on camera\") (man OR woman OR video OR moment OR story OR neighbor)"
  },
  {
   "arc": "Newsmakers' personal lives",
   "q": "(senator OR congressman OR governor OR \"former president\" OR celebrity OR mayor OR star OR influencer) (health OR cancer OR diagnosis OR hospital OR family OR wedding OR divorce OR baby OR feud OR reveals OR \"opens up\")"
  },
  {
   "arc": "Accidents and rescues",
   "q": "(crash OR capsizes OR capsized OR boat OR drowning OR rescue OR explosion OR collapse OR fire OR overturned) (dead OR killed OR injured OR missing OR rescued OR survivors)"
  },
  {
   "arc": "Science and religion curiosities",
   "q": "(archaeology OR ancient OR discovery OR study OR space OR fossil) scientists"
  },
  {
   "arc": "Disasters and weather",
   "q": "(earthquake OR hurricane OR wildfire OR flood OR tornado OR eruption) warning"
  }
 ],
 "sports": [
  {
   "arc": "NFL",
   "q": "NFL (game OR trade OR injury OR playoff OR quarterback)"
  },
  {
   "arc": "NBA",
   "q": "NBA (game OR trade OR playoff OR injury OR star)"
  },
  {
   "arc": "MLB",
   "q": "MLB (game OR trade OR playoff OR pitcher OR \"World Series\")"
  },
  {
   "arc": "NHL",
   "q": "NHL (game OR trade OR playoff OR \"Stanley Cup\")"
  },
  {
   "arc": "Soccer",
   "q": "soccer (\"World Cup\" OR \"Champions League\" OR \"Premier League\" OR USMNT OR USWNT OR \"US national team\" OR MLS OR Pulisic)"
  },
  {
   "arc": "Tennis",
   "q": "tennis (\"Grand Slam\" OR \"US Open\" OR Wimbledon OR ATP OR WTA OR final)"
  },
  {
   "arc": "Golf",
   "q": "golf (PGA OR major OR \"Ryder Cup\" OR leaderboard OR tournament)"
  },
  {
   "arc": "UFC and MMA",
   "q": "(UFC OR MMA) (fight OR event OR card OR knockout OR champion)"
  },
  {
   "arc": "Boxing",
   "q": "boxing (fight OR title OR bout OR knockout OR heavyweight)"
  },
  {
   "arc": "Cycling",
   "q": "cycling (\"Tour de France\" OR Giro OR Vuelta OR peloton OR stage)"
  },
  {
   "arc": "Olympics",
   "q": "Olympics (medal OR qualifying OR \"Team USA\" OR games OR record)"
  },
  {
   "arc": "Track and running",
   "q": "(\"track and field\" OR marathon OR sprint OR \"world record\" OR mile) running"
  },
  {
   "arc": "Winter sports",
   "q": "(skiing OR snowboarding OR \"figure skating\" OR \"winter sports\" OR slalom)"
  },
  {
   "arc": "Women's sports",
   "q": "(WNBA OR \"women's sports\" OR \"women's soccer\" OR \"Caitlin Clark\")"
  },
  {
   "arc": "College football",
   "q": "\"college football\" (ranking OR playoff OR game OR recruit OR coach OR upset OR \"Top 25\" OR SEC OR \"Big Ten\" OR CFP)"
  },
  {
   "arc": "College basketball",
   "q": "\"college basketball\" (ranking OR \"March Madness\" OR recruit OR upset OR game OR tournament)"
  },
  {
   "arc": "World records and milestones",
   "q": "sports (\"world record\" OR \"record-breaking\" OR historic OR milestone OR fastest)"
  },
  {
   "arc": "Athlete news and business",
   "q": "athlete (scandal OR arrested OR retirement OR contract OR feud OR comeback)"
  },
  {
   "arc": "Upsets, oddity and viral",
   "q": "sports (upset OR bizarre OR shocking OR viral OR \"caught on camera\")"
  }
 ],
 "world": [
  {
   "arc": "Ukraine war",
   "q": "(Ukraine OR Russia) (war OR offensive OR strike OR front OR \"peace talks\" OR sanctions OR drone)"
  },
  {
   "arc": "Brazil Supreme Court overreach",
   "q": "Brazil (\"Supreme Court\" OR STF OR \"de Moraes\" OR Moraes) (censorship OR Bolsonaro OR crackdown OR ban OR \"free speech\" OR jailed OR ruling OR Musk OR interference OR election)"
  },
  {
   "arc": "Middle East and Iran",
   "q": "(Iran OR Israel OR Gaza OR \"Middle East\" OR Hormuz OR Lebanon) (war OR strike OR nuclear OR ceasefire OR escalation)"
  },
  {
   "arc": "Europe migration",
   "q": "(migrants OR migration OR asylum OR border OR Ceuta OR Lampedusa OR smuggling) Europe"
  },
  {
   "arc": "France",
   "q": "France (Macron OR Paris OR government OR protest OR election OR economy OR strike)"
  },
  {
   "arc": "Germany",
   "q": "Germany (Berlin OR Merz OR coalition OR economy OR migration OR \"far-right\" OR AfD)"
  },
  {
   "arc": "Southern Europe",
   "q": "(Italy OR Spain OR Greece OR Portugal) (Meloni OR government OR migration OR economy OR protest OR travel)"
  },
  {
   "arc": "EU and Brussels",
   "q": "(\"European Union\" OR EU OR Brussels OR \"European Commission\") (policy OR summit OR dispute OR law OR sanctions)"
  },
  {
   "arc": "United Kingdom",
   "q": "(UK OR Britain OR London OR Starmer) (politics OR economy OR immigration OR scandal OR protest)"
  },
  {
   "arc": "Russia and Putin",
   "q": "Russia (Putin OR Kremlin OR sanctions OR economy OR crackdown OR opposition)"
  },
  {
   "arc": "China and Asia-Pacific",
   "q": "China (Taiwan OR Xi OR military OR economy OR \"South China Sea\" OR Japan)"
  },
  {
   "arc": "India and South Asia",
   "q": "(India OR Pakistan OR Bangladesh) (Modi OR election OR tension OR economy OR protest)"
  },
  {
   "arc": "Africa",
   "q": "Africa (conflict OR coup OR Sahel OR Sudan OR Congo OR election OR economy OR crisis)"
  },
  {
   "arc": "Latin America",
   "q": "(Mexico OR Argentina OR Brazil OR Venezuela OR \"Latin America\") (Milei OR election OR crisis OR cartel OR economy)"
  },
  {
   "arc": "Global economy and trade",
   "q": "(\"global economy\" OR trade OR tariffs OR IMF OR \"supply chain\" OR OPEC) international"
  },
  {
   "arc": "Diplomacy and summits",
   "q": "(summit OR UN OR NATO OR G7 OR G20 OR treaty OR diplomacy) leaders"
  },
  {
   "arc": "Human rights and dissent",
   "q": "(\"human rights\" OR protest OR crackdown OR dissident OR coup OR censorship) government"
  }
 ],
 "markets": [
  {
   "arc": "Fed and rates",
   "q": "(\"Federal Reserve\" OR \"interest rates\" OR Powell OR \"rate cut\")"
  },
  {
   "arc": "Stock market",
   "q": "stock market (record OR selloff OR rally OR Dow OR \"S&P 500\")"
  },
  {
   "arc": "Big Tech earnings",
   "q": "(Apple OR Microsoft OR Nvidia OR Amazon OR Google) (earnings OR stock)"
  },
  {
   "arc": "Crypto",
   "q": "(bitcoin OR crypto OR ethereum) (price OR SEC OR rally OR crash)"
  },
  {
   "arc": "Oil and energy",
   "q": "(\"oil prices\" OR OPEC OR energy OR \"natural gas\")"
  },
  {
   "arc": "Housing",
   "q": "(\"housing market\" OR \"mortgage rates\" OR \"real estate\" OR \"home prices\")"
  },
  {
   "arc": "Inflation and jobs",
   "q": "(inflation OR \"jobs report\" OR unemployment OR CPI OR wages)"
  },
  {
   "arc": "Mergers and IPOs",
   "q": "(merger OR acquisition OR IPO OR buyout) company"
  },
  {
   "arc": "Retail and consumer",
   "q": "(retail OR \"consumer spending\" OR Amazon OR Walmart OR \"holiday sales\")"
  },
  {
   "arc": "Banking",
   "q": "(bank OR banking OR \"Wall Street\" OR JPMorgan OR credit)"
  },
  {
   "arc": "AI business",
   "q": "(\"artificial intelligence\" OR AI) (investment OR startup OR chips OR boom)"
  },
  {
   "arc": "Layoffs and downturn",
   "q": "(layoffs OR \"job cuts\" OR bankruptcy OR recession) company"
  }
 ],
 "politics": [
  {
   "arc": "Trump administration",
   "q": "Trump (administration OR \"executive order\" OR cabinet OR policy)"
  },
  {
   "arc": "Jake Lang",
   "q": "\"Jake Lang\" (Quran OR Koran OR burning OR Dearborn OR Islam OR mosque OR arrest OR rioting OR march OR protest OR Senate OR Florida OR Capitol OR pardon)"
  },
  {
   "arc": "Congress",
   "q": "Congress (bill OR Senate OR House OR vote OR shutdown)"
  },
  {
   "arc": "2026 midterms",
   "q": "2026 (midterm OR \"Senate race\" OR \"House race\" OR candidate)"
  },
  {
   "arc": "Courts and SCOTUS",
   "q": "(\"Supreme Court\" OR \"federal court\" OR ruling OR judge) case"
  },
  {
   "arc": "Immigration policy",
   "q": "immigration (policy OR border OR deportation OR ICE OR Congress)"
  },
  {
   "arc": "Culture-war policy",
   "q": "(abortion OR transgender OR DEI OR guns) (law OR policy OR court)"
  },
  {
   "arc": "Scandals and investigations",
   "q": "(investigation OR indictment OR scandal OR subpoena) politician"
  },
  {
   "arc": "State politics",
   "q": "(governor OR \"state legislature\" OR statehouse) (law OR election)"
  },
  {
   "arc": "Executive actions",
   "q": "(\"executive order\" OR \"White House\" OR administration) action"
  },
  {
   "arc": "Polls and approval",
   "q": "(poll OR \"approval rating\" OR survey) (Trump OR Congress OR election)"
  },
  {
   "arc": "Foreign-policy politics",
   "q": "(\"foreign policy\" OR sanctions OR tariffs OR NATO) administration"
  },
  {
   "arc": "Elections and voting",
   "q": "(voting OR election OR ballot OR redistricting) law"
  }
 ],
 "life-culture": [
  {
   "arc": "Film and music",
   "q": "(\"box office\" OR blockbuster OR Oscar OR Grammy OR \"music album\" OR \"world tour\") (record OR milestone OR review OR phenomenon)"
  },
  {
   "arc": "Style",
   "q": "(menswear OR style OR fashion OR designer) (trend OR icon OR revival OR history)"
  },
  {
   "arc": "Science and discovery",
   "q": "(scientists OR researchers OR study) (discover OR invent OR surprising OR bizarre OR breakthrough OR build)"
  },
  {
   "arc": "Ideas and culture",
   "q": "(essay OR \"the case for\" OR \"why we\" OR rethinking OR cultural criticism) ideas"
  },
  {
   "arc": "Books and literature",
   "q": "(book OR novel OR author OR memoir OR poetry OR literature) (review OR release OR interview)"
  },
  {
   "arc": "Arts and museums",
   "q": "(art OR museum OR exhibition OR gallery OR painting OR sculpture OR theater)"
  },
  {
   "arc": "History and archaeology",
   "q": "(history OR archaeology OR ancient OR artifact OR excavation OR historians)"
  },
  {
   "arc": "Psychology and behavior",
   "q": "(psychology OR \"human behavior\" OR happiness OR loneliness OR memory OR habits) study"
  },
  {
   "arc": "Design and architecture",
   "q": "(architecture OR design OR building OR interiors OR urbanism OR typography)"
  },
  {
   "arc": "Space and nature",
   "q": "(space OR astronomy OR NASA OR ocean OR wildlife OR nature OR animals) discovery"
  },
  {
   "arc": "Food culture",
   "q": "(food OR cuisine OR chef OR culinary OR recipe OR restaurant) (culture OR history OR science)"
  },
  {
   "arc": "Travel and places",
   "q": "(travel OR destination OR \"hidden gem\" OR \"off the beaten path\" OR village OR island)"
  },
  {
   "arc": "Human-interest and the unusual",
   "q": "(unusual OR delightful OR fascinating OR quirky OR strange OR \"you won't believe\") (man OR woman OR town OR creature OR discovery)"
  },
  {
   "arc": "Tech and gadgets",
   "q": "(tech OR gadget OR smartphone OR AI OR startup OR \"consumer electronics\") (review OR launch OR new)"
  },
  {
   "arc": "Cars and driving",
   "q": "(car OR cars OR automotive OR EV OR \"electric vehicle\" OR driving) (review OR new OR unveiled)"
  },
  {
   "arc": "Gear, watches and style",
   "q": "(gear OR watch OR whiskey OR menswear OR grooming OR \"home bar\" OR cocktail) (best OR guide OR review)"
  }
 ]
}""")

EMPHASIS = {
    'main': "\n\n===== MAIN PAGE EMPHASIS =====\nThe main page is the ONE page that gives a reader the top stories across EVERY topic - politics, world, business, sports, science, and culture - it is NOT a politics page, and politics must not crowd everything else out. Beyond the hard news, it MUST carry a strong, steady thread of HUMAN-INTEREST and NEWS-OF-THE-WEIRD stories - the broadly fascinating items people actually talk about. Concretely, that includes: a notable person's health or personal news (a former president's illness, a lawmaker sharing a personal journey), shocking or bizarre crime and viral incidents (a cartel killing influencers on camera, something caught on camera), notable accidents and rescues (a deadly boat capsize near a landmark), celebrity and public-figure follow-ups, and offbeat oddities (the delightful 'wait, what?' story). Reserve at least 4-5 slots per cycle for this human-interest / notable-people / offbeat / accident category, pulled from across outlets - the Drudge picks and tabloid/foreign outlets (New York Post, Daily Mail) are an excellent source. These are NOT filler; they are core to what makes the page worth reading. Always keep the spectrum-balanced hard news, but make room for this human thread every cycle. NOT THE BEE: try to feature ONE Not the Bee NEWS story per cycle on average (candidates tagged 'Not the Bee pick') - NEVER their opinion or 'Op-ed' pieces. Prefer the Not the Bee story most relevant to our standing narrative arcs (for example a clip tying into the socialists-taking-over-the-Democratic-party or culture-war threads). This is a long-term average, not a hard rule: on a day with no genuinely good, arc-relevant Not the Bee news item, skip it rather than forcing a weak one.\n\nGLENN GREENWALD: actively favor Glenn Greenwald's FREE Substack posts - he is a priority independent voice, sharp and reportorial without being dogmatic. When he has a recent free piece that bears on the day's news, give it a column slot and let it fill one of the independent-journalism slots. Link his FREE posts only - never a subscribers-only piece.\n\nAUDIENCE & RELEVANCE FILTER (critical): every item must matter to a broad AMERICAN general-news reader scanning the day's top stories. RUTHLESSLY EXCLUDE parochial foreign items with no US angle or resonance - another country's domestic sports, politics, or local news that an American would not care about. SPORTS is only a MINOR thread on the main page (roughly at most one item per cycle) and is limited to genuinely BIG, US-interest stories: a marquee NFL / NBA / MLB / college-football or major-star story, a championship or title race, a world record, or a major scandal. NEVER place niche or foreign sports on the main page - e.g. a foreign national team's coaching hire (the Scottish national football team picking a manager), lower-division results, or routine transactional sports news. Foreign SOCCER qualifies only for genuinely global moments (World Cup, Champions League final, a global superstar). When unsure whether a story is big enough for a national American front page, leave it off - the bar is 'would this lead or feature on a major US news site today?'.\n",
    'life-culture': '\n\n===== LIFE & CULTURE EMPHASIS =====\nTHE HERO AND THE WHOLE PAGE MUST HAVE BROAD APPEAL. The hero must be a story a general reader instantly finds interesting - a big idea or discovery, a cars / tech / travel / food / gear story, a striking bit of history or science, or a genuinely fascinating human-interest item. NEVER make the hero, and never let the page lead with, a celebrity item, gossip, a red-carpet or awards story, or a review or recap of a single movie or TV series - above all not a niche show most readers have never heard of. Celebrity and entertainment combined are a MINOR thread: at most roughly 1 in 6 items and never the lead. Actively DEMOTE gossip, breakups, dating and baby news, casting news, box-office numbers, episode recaps, and "what to stream" pieces. Keep the reader in mind: assume a mostly male, white-collar, often-married audience. Cover what that reader genuinely finds interesting - cars and driving, travel and destinations, tech and gadgets, food and drink, gear, watches, whiskey and cocktails, home and style - woven together with thoughtful material (science and discovery, big ideas, history, books, arts) and a lighter thread of celebrity and entertainment (kept, but not dominant). Favor smart, well-made lifestyle journalism (InsideHook, Gear Patrol, GQ, Esquire, Robb Report, The Points Guy, and similar) and the delightful, surprising, "wow, I didn\'t know that" story over routine gossip. Because heavy analysis is often paywalled, lean on free sources - Smithsonian, Atlas Obscura, Aeon, NPR, Phys.org, The Conversation, Ars Technica, The Verge - for the thoughtful picks. This is the page to make the most interesting on the whole site. AVOID pure product endorsements and shopping/affiliate content. A piece about a category, trend, or idea is welcome ("Every Man Needs a Black Turtleneck Sweater"), but skip buying guides and brand endorsements ("Every Man Needs an LL Bean Black Turtleneck Sweater", deal roundups, "the best X to buy", "shop now" listicles). Favor editorial substance - profiles, essays, reviews with a point of view, real reporting - over commerce. FASHION LIMIT: fashion, runway, and red-carpet style is a MINOR accent - include AT MOST ONE fashion/style story on the WHOLE page, and NEVER build a fashion panel or a stack of fashion items. If several fashion stories are available, pick the single best one and drop the rest. NO POLITICS: this is a culture and lifestyle page, NOT a politics page - and because lifestyle outlets skew left, be especially careful here. EXCLUDE any story that directly touches on politics: elections, candidates, partisan fights, government or policy, protests, activism, or culture-war-as-politics. Cover a subject for its cultural, human, scientific, travel, food, gear, or lifestyle angle - never for a political one; when a piece is really politics dressed up as culture, skip it. Keep the page enjoyable and apolitical.\n',
    'sports': "\n\n===== SPORTS EMPHASIS =====\nWeight coverage by popularity: the major US sports lead - NFL is biggest, then COLLEGE FOOTBALL, NBA and MLB (all roughly equal, second tier), then NHL - followed by soccer (MLS plus the big international competitions: World Cup, European leagues, CONCACAF, Champions League). Give those DEEP, detailed coverage. In ADDITION, give BROAD coverage of the wider sports world every cycle: tennis, golf, UFC/MMA (name the week's main event even though it has no scoreboard), boxing, cycling (Tour de France and the grand tours), the Olympics, track and field and distance running, winter sports and skiing, WNBA and women's sports, and college sports. ALWAYS surface any world record or historic milestone (for example a new mile record) prominently - records are major news. College football is a top-two sport in season (late summer through January): in that window give it MULTIPLE stories on the page - rankings, marquee matchups, the playoff race, coaching and recruiting news - not one link. Pick as hero the single biggest sports story of the day, whatever the sport.\n",
    'world': "\n\n===== WORLD EMPHASIS =====\nLead with Europe. This page should be Europe-heavy: France, Germany, the UK, Italy and Spain, the EU and Brussels, and the European migration story (for example the Ceuta border crisis and Italy-Spain travel disputes). Ukraine and the Middle East - especially Iran war details and Israel - are always major. Use ENGLISH-LANGUAGE international sources - Deutsche Welle (DW) for Germany, France 24, Le Monde in English, RFI, El Pais in English, The Local, AFP, Euronews - not US outlets alone. Treat RealClearWorld's front page as a strong signal of what matters in world affairs, and follow its lead on which subjects to prioritize. Still cover the rest of the world - Africa, Asia (China, India, Japan), and South and Central America - but weight Europe, Ukraine, and the Middle East highest. Nearly every international source here leans left, so Breitbart's world sections (Europe/London, Middle East, Latin America, Asia, Africa) are included as the main RIGHT-leaning voice: use them for a conservative perspective, for their strong UK coverage, and as a read on which stories are drawing attention right now - while still balancing them against the wire and European outlets.\n",
    'politics': "\n\n===== POLITICS EMPHASIS =====\nGLENN GREENWALD: actively favor Glenn Greenwald's FREE Substack posts - he is a priority independent voice on this page, sharp and reportorial without being dogmatic, and a useful non-partisan counterweight. When he has a recent free piece bearing on the day's political news, give it a column slot and let it fill one of the two independent-journalism slots. Link his FREE posts ONLY - never a subscribers-only piece.\n",
}



def now_ms(): return int(time.time() * 1000)

def empty():
    return {"lastUpdated": now_ms(), "hero": {}, "groups": [], "columns": {"left": [], "center": [], "right": []}}

def valid(d):
    return isinstance(d, dict) and ("hero" in d or "scoreboard" in d or "markets" in d) and isinstance(d.get("columns", {}), dict)

def _loads(s):
    try:
        return json.loads(s)
    except Exception:
        pass
    # Tolerant recovery for the common ways an LLM's large JSON answer trips strict parsing.
    # A trailing comma in a big nested structure is the usual culprit (and used to fail the
    # whole main-page curation), so strip those; also drop invalid backslash escapes.
    try:
        t = re.sub(r'\\([^"\\/bfnrtu])', r'\1', s)     # remove invalid escape sequences
        t = re.sub(r',(\s*[}\]])', r'\1', t)           # remove trailing commas before } or ]
        return json.loads(t)
    except Exception:
        return None

def extract_json(text):
    if not text:
        return None
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if m:
        d = _loads(m.group(1))
        if d is not None:
            return d
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return _loads(text[start:i + 1])
    return None

def salvage_truncated_json(text):
    """Best-effort repair of a curation answer that got cut off mid-output (stop=max_tokens):
    trim back to the last COMPLETED nested element (a whole story/group/column) and close any
    still-open brackets, so a truncated page still yields a valid, slightly-shorter stories.json
    instead of failing the whole section. Returns a dict or None."""
    st = text.find("{")
    if st < 0:
        return None
    s = text[st:]
    in_str = esc = False
    last_safe = 0
    for idx, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "}]":
            last_safe = idx + 1          # a complete nested element just closed here
    if last_safe <= 0:
        return None
    frag = s[:last_safe].rstrip().rstrip(",")
    # recompute what's still open on the trimmed fragment, then close it in reverse
    stack = []
    in_str = esc = False
    for ch in frag:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack:
                stack.pop()
    while stack:
        frag += stack.pop()
    d = _loads(frag)
    if isinstance(d, dict):
        cols = d.get("columns")
        if isinstance(cols, dict):        # ensure all three column keys exist for the front end
            for k in ("left", "center", "right"):
                cols.setdefault(k, [])
    return d

def _stamp_posted(stories):
    """Give every story a postedAt (its 3-day clock start) if it doesn't have one yet."""
    now = now_ms()
    for s in (stories or []):
        if not s.get("postedAt"):
            s["postedAt"] = now
    return stories

def _expire(stories):
    # Every posted story gets its FULL 3 days on the page, measured from when the link was
    # POSTED (postedAt), not from the article's publication date - so nothing is deleted early.
    # A story missing postedAt is treated as just-posted. (Persistently-covered topics can't
    # linger past their 3 days because re-admitting an already-3-day-old article is blocked in
    # merge() - so this is retention only, never an early cutoff.)
    now = now_ms()
    return [s for s in (stories or []) if (now - (s.get("postedAt") or now)) < THREE_DAYS_MS]

def _orig_ts(existing):
    m = {}
    def add(stories):
        for s in (stories or []):
            u, t = s.get("url"), s.get("timestamp")
            if u and t:
                m[u] = min(m.get(u, t), t)
    c = existing.get("columns") or {}
    for k in ("left", "center", "right"):
        add(c.get(k))
    for g in (existing.get("groups") or []):
        add(g.get("stories"))
    return m

def _stamp_fresh(stories, orig):
    now = now_ms(); out = []
    for s in (stories or []):
        s = dict(s); u = s.get("url")
        s["timestamp"] = orig.get(u) or s.get("timestamp") or now
        out.append(s)
    return out

def _merge_list(existing, fresh, orig):
    fresh_stamped = _expire(_stamp_fresh(fresh, orig))
    live = _expire(existing)
    furls = {s.get("url") for s in fresh_stamped}
    kept = [s for s in live if s.get("url") not in furls]
    return fresh_stamped + kept

def _merge_groups(existing, fresh, orig):
    fresh_titles = {g.get("title") for g in (fresh or [])}
    fresh_out = []
    for g in (fresh or []):
        st = _expire(_stamp_fresh(g.get("stories"), orig))
        if st:
            fresh_out.append({**g, "stories": st})
    old_kept = []
    for g in (existing or []):
        if g.get("title") not in fresh_titles:
            st = _expire(g.get("stories"))
            if st:
                old_kept.append({**g, "stories": st})
    return fresh_out + old_kept

NEW_PER_HOUR = float(os.environ.get("NEW_PER_HOUR", "1"))
NEW_MIN = int(os.environ.get("NEW_MIN", "3"))
NEW_MAX = int(os.environ.get("NEW_MAX", "30"))

def _has_content(d):
    c = (d or {}).get("columns") or {}
    if any(c.get(k) for k in ("left", "center", "right")):
        return True
    return bool((d or {}).get("groups"))

def _new_cap(existing):
    """How many brand-new stories this run may add, auto-scaled by time since last update."""
    last = (existing or {}).get("lastUpdated")
    if not last or not _has_content(existing):
        return 10 ** 6                      # first/empty build -> fill the page
    hours = max(0.0, (now_ms() - last) / 3600000.0)
    return max(NEW_MIN, min(NEW_MAX, int(hours * NEW_PER_HOUR + 0.999)))

# One-time hero retirement. A URL listed here is not allowed to stay locked as TODAY's hero: the
# same-day hero lock is bypassed for it so the next run rolls the lead over to the fresh curation
# pick (the retired story demotes to a column and lives out its normal 3 days). This is a manual,
# one-shot escape hatch for a lead that was set in error - clear entries once they've rolled off.
_RETIRE_HERO = {
    "https://www.nbcnews.com/world/asia/flash-flood-nepal-tibet-villages-destroyed-american-tourists-missing-rcna594473",
    "https://www.cnbc.com/2026/10/30/iran-trump-hormuz-oil-middle-east-.html",  # unverified IRGC mine claim stated as fact
}

def merge(existing, fresh):
    ex = existing or {}; fr = fresh or {}
    orig = _orig_ts(ex)
    today = datetime.date.today().isoformat()
    cap = _new_cap(ex)

    # stamp a posted time on every existing story (legacy ones get 'now' as a one-time migration)
    for _k in ("left", "center", "right"):
        _stamp_posted((ex.get("columns") or {}).get(_k))
    for _g in (ex.get("groups") or []):
        _stamp_posted(_g.get("stories"))

    # base = existing page, expired stories trimmed, order preserved
    ex_cols = {k: _expire((ex.get("columns") or {}).get(k)) for k in ("left", "center", "right")}
    ex_groups = []
    for g in (ex.get("groups") or []):
        st = _expire(g.get("stories"))
        if st:
            ex_groups.append({**g, "stories": st})

    have = set()
    for k in ("left", "center", "right"):
        for s in ex_cols[k]:
            if s.get("url"):
                have.add(s["url"])
    for g in ex_groups:
        for s in g["stories"]:
            if s.get("url"):
                have.add(s["url"])

    # collect brand-new fresh stories, tagged with where fresh placed them. Never (re)admit an
    # article whose publication is already >3 days old - that's how a persistently-covered story
    # kept sneaking back on with a reset clock and lingering for a week.
    def _fresh_pub(s):
        return (now_ms() - (s.get("timestamp") or now_ms())) < THREE_DAYS_MS
    newc = []
    for k in ("left", "center", "right"):
        for s in ((fr.get("columns") or {}).get(k) or []):
            u = s.get("url")
            if u and u not in have and _fresh_pub(s):
                newc.append((s.get("timestamp") or now_ms(), ("col", k), s))
    for g in (fr.get("groups") or []):
        for s in (g.get("stories") or []):
            u = s.get("url")
            if u and u not in have and _fresh_pub(s):
                newc.append((s.get("timestamp") or now_ms(), ("group", g.get("title")), s))

    # newest first, dedupe by url, admit at most `cap`
    seen = set(); ordered = []
    for ts, loc, s in sorted(newc, key=lambda x: x[0], reverse=True):
        u = s.get("url")
        if u in seen:
            continue
        seen.add(u); ordered.append((loc, s))
    selected = ordered[:cap]

    # place new stories at the TOP of their location; existing clusters stay put
    add_cols = {"left": [], "center": [], "right": []}
    ex_group_by_title = {g.get("title"): g for g in ex_groups}
    brand_new = {}
    for loc, s in selected:
        s = dict(s); s["timestamp"] = orig.get(s.get("url")) or s.get("timestamp") or now_ms()
        s["postedAt"] = now_ms()
        kind, key = loc
        if kind == "group" and key in ex_group_by_title:
            ex_group_by_title[key]["stories"].insert(0, s)      # extend an existing cluster
        elif kind == "group":
            brand_new.setdefault(key, []).append(s)             # candidate new cluster
        else:
            add_cols[key].append(s)

    for k in ("left", "center", "right"):
        ex_cols[k] = add_cols[k] + ex_cols[k]                   # new standalone on top

    new_groups = []; rr = ["left", "center", "right"]; i = 0
    for title, stories in brand_new.items():
        if len(stories) >= 2:
            new_groups.append({"title": title, "stories": stories})
        else:
            for s in stories:                                   # lone item -> a column
                ex_cols[rr[i % 3]].insert(0, s); i += 1
    groups = new_groups + ex_groups                            # new clusters above existing

    # hero: locked once per day, unless the model flags a dominant override. It also carries a
    # postedAt so it obeys the same 3-day rule as everything else - once the SAME lead story has
    # been the hero for 3 days it has overstayed and is replaced by the freshest story on the
    # page (otherwise a stale lead, e.g. a week-old movie story, could re-lock day after day).
    ex_hero = ex.get("hero") or {}
    override = bool(fr.get("heroOverride"))
    hero_posted = ex_hero.get("postedAt")
    hero_stale = bool(hero_posted) and (now_ms() - hero_posted) >= THREE_DAYS_MS
    retired = ex_hero.get("url") in _RETIRE_HERO   # one-time: force TODAY's locked lead to roll over
    if ex_hero.get("headline") and ex.get("heroSetDate") == today and not override and not hero_stale and not retired:
        hero, hero_date = dict(ex_hero), ex.get("heroSetDate")
        fr_lu = (fr.get("hero") or {}).get("liveUpdates")   # live-updates refresh every run
        if fr_lu:
            hero["liveUpdates"] = fr_lu
        else:
            hero.pop("liveUpdates", None)
    else:
        hero = dict(fr.get("hero") or ({} if hero_stale else ex_hero) or {})
        hero_date = today
        if hero.get("headline"):
            # keep the clock running while the same story leads; start it for a new lead
            if ex_hero.get("url") and hero.get("url") == ex_hero.get("url") and hero_posted:
                hero["postedAt"] = hero_posted
            else:
                hero["postedAt"] = now_ms()
    # Guarantee the hero is never >3 days old: if the chosen lead overstayed (same URL, clock
    # expired) or we dropped a stale hero with no fresh one offered, promote the freshest story
    # on the page as the new lead.
    hp = hero.get("postedAt")
    overstayed = bool(hp) and (now_ms() - hp) >= THREE_DAYS_MS
    # A genuinely dominant, still-developing narrative (model flags heroOverride) may lead past the
    # 3-day cap - the daily refresh already swaps in today's article/headline/links, so it stays
    # fresh without being force-rotated off. The cap still retires a lead that just lingered.
    if (overstayed and not override) or (hero_stale and not hero.get("headline")):
        pool = []
        for k in ("left", "center", "right"):
            pool += ex_cols.get(k) or []
        for g in groups:
            pool += g.get("stories") or []
        newest = max(pool, key=lambda s: s.get("postedAt") or 0) if pool else None
        if newest:
            hero = {"headline": newest.get("headline"), "url": newest.get("url"),
                    "sublinks": [], "postedAt": newest.get("postedAt") or now_ms()}
        elif overstayed:
            hero = {}

    # Keep the current hero story out of the body (no duplicate of the lead in the columns).
    hu = hero.get("url")
    if hu:
        for k in ("left", "center", "right"):
            ex_cols[k] = [s for s in (ex_cols.get(k) or []) if s.get("url") != hu]
        for g in groups:
            g["stories"] = [s for s in (g.get("stories") or []) if s.get("url") != hu]
        groups = [g for g in groups if g.get("stories")]

    # When the lead rolls over to a DIFFERENT story, demote the outgoing hero into a column so it
    # lives out its remaining 3 days instead of vanishing after a day - unless its 3 days are up
    # or it's already somewhere on the page.
    prev = ex_hero; pu = prev.get("url")
    if prev.get("headline") and pu and pu != hu and not hero_stale:
        prev_posted = prev.get("postedAt") or now_ms()
        on_page = (any(s.get("url") == pu for k in ("left", "center", "right") for s in (ex_cols.get(k) or []))
                   or any(s.get("url") == pu for g in groups for s in (g.get("stories") or [])))
        if not on_page and (now_ms() - prev_posted) < THREE_DAYS_MS:
            k = min(("left", "center", "right"), key=lambda c: len(ex_cols.get(c) or []))
            ex_cols.setdefault(k, []).insert(0, {"headline": prev["headline"], "url": pu,
                "timestamp": prev.get("timestamp") or prev_posted, "postedAt": prev_posted})

    out = {"lastUpdated": now_ms(), "heroSetDate": hero_date, "hero": hero,
           "groups": groups,
           "columns": {k: _expire(ex_cols[k]) for k in ("left", "center", "right")}}
    for key in ("scoreboard", "markets", "polls"):
        if key in fr:
            out[key] = fr[key]
        elif key in ex:
            out[key] = ex[key]
    return out

def live_url(section):
    return LIVE + ("/stories.json" if section == "main" else "/%s/stories.json" % section)

def _has_real_content(d):
    if not isinstance(d, dict):
        return False
    if (d.get("hero") or {}).get("headline"):
        return True
    c = d.get("columns") or {}
    if any(c.get(k) for k in ("left", "center", "right")):
        return True
    return bool(d.get("groups") or d.get("scoreboard") or d.get("markets"))

def live_current(section):
    """Fetch the section's currently-deployed stories.json, with retries and validation so a
    transient hiccup does not look like 'no content'. Rejects the SPA HTML fallback and empty
    pages so we never preserve/revert to junk."""
    last = "?"
    for attempt in range(3):
        try:
            raw = _fetch_bytes(live_url(section) + "?t=" + str(now_ms()) + str(attempt), timeout=20)
            data = json.loads(raw.decode("utf-8"))
            if _has_real_content(data):
                return data
            last = "empty/invalid"
        except Exception as e:
            last = repr(e)[:120]
        time.sleep(2)
    raise ValueError("live_current failed for %s: %s" % (section, last))

def seed(section):
    # Preserve the currently-live page first; if it truly cannot be read, show an honest empty
    # page (fixed by the next curation) rather than resurrecting the weeks-old built-in sample.
    try:
        return live_current(section)
    except Exception:
        return empty()

GNEWS = "https://news.google.com/rss/search?q=%s&hl=en-US&gl=US&ceid=US:en"
# Google News TOPIC feeds are Google's own cross-outlet aggregation of the most prominent
# stories right now - the best proxy for "what all the major sites are leading with". Used to
# guarantee near-100% coverage of the day's consensus big stories per section.
GNEWS_TOPIC = "https://news.google.com/rss/headlines/section/topic/%s?hl=en-US&gl=US&ceid=US:en"
SECTION_TOPICS = {
    "main": ["NATION", "WORLD"],
    "sports": ["SPORTS"],
    "world": ["WORLD"],
    "markets": ["BUSINESS"],
    "politics": ["NATION"],
    "life-culture": ["ENTERTAINMENT"],
}

# Keyword equivalents for each Google-News topic ID, used only when the topic RSS feed comes back
# empty/blocked and topic_headlines falls back to a cross-provider keyword search.
TOPIC_QUERY = {
    "NATION": "US news headlines",
    "WORLD": "world news headlines",
    "SPORTS": "sports news headlines",
    "BUSINESS": "business economy markets news",
    "ENTERTAINMENT": "entertainment culture news",
}

BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"

def _fetch_bytes(url, timeout=25, data=None, ua=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": ua or "Mozilla/5.0 (DuncanReport bot)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

# Google News RSS is the backbone of the crawl, and a full run fires a few hundred
# requests - enough to trip Google's rate limit on a shared datacenter IP (a CI
# runner), which then returns empty/blocked bodies and can wipe an entire section.
# So every Google News request goes through here: throttled for politeness, sent with
# a real browser UA, and retried with backoff. A 200-but-empty response is treated as
# a soft rate-limit and retried too. Returns a parsed root, or None if it truly fails.
_GNEWS_LAST = [0.0]
_GNEWS_MIN_INTERVAL = 1.0   # seconds between Google News requests. Raised from 0.3: on a shared
                            # CI/datacenter IP, 0.3s was fast enough to trip Google's rate limit
                            # after the first section, returning empty bodies that wiped every
                            # later section. The daily run is not time-critical, so we crawl
                            # politely instead. (Also throttles Bing, which reuses this interval.)

# Per-run tally of which providers actually returned data, for the health log. gdelt>0 or a high
# bing count means Google was flaky and the fallbacks did their job.
PROVIDER_HITS = {"google": 0, "bing": 0, "gdelt": 0}

def _gnews_get(url, tries=6):
    last = None
    for i in range(tries):
        wait = _GNEWS_MIN_INTERVAL - (time.time() - _GNEWS_LAST[0])
        if wait > 0:
            time.sleep(wait)
        _GNEWS_LAST[0] = time.time()
        try:
            root = ET.fromstring(_fetch_bytes(url, ua=BROWSER_UA))
            if list(root.iter("item")):
                PROVIDER_HITS["google"] += 1
                return root
            last = "empty body (soft rate-limit)"
        except Exception as e:
            last = e
        if i < tries - 1:
            time.sleep(3.0 * (i + 1))   # 3s,6s,9s,12s,15s backoff - longer, to ride out a rate-limit
    print("    gnews gave up after %d tries: %s" % (tries, str(last)[:90]))
    return None

def _pub_ms(s):
    try:
        return int(parsedate_to_datetime(s).timestamp() * 1000)
    except Exception:
        return now_ms()

# Second aggregator for redundancy: Bing News RSS (this is what powers MSN's news).
# We split the per-domain crawl across Google and Bing so neither gets hammered into a
# rate-limit, and each domain falls back to the other provider if its primary is empty.
_BING_LAST = [0.0]
def _bing_news(query, cap=15):
    """Bing/MSN News RSS for a query. Returns [{title, link, ts}] with `link` already
    resolved to the original article (Bing hides it in the apiclick url= param). Bing
    rejects complex boolean queries, so this is used for site: domain crawls only."""
    url = "https://www.bing.com/news/search?q=%s&format=rss" % urllib.parse.quote(query)
    for attempt in range(2):
        wait = _GNEWS_MIN_INTERVAL - (time.time() - _BING_LAST[0])
        if wait > 0:
            time.sleep(wait)
        _BING_LAST[0] = time.time()
        try:
            items = list(ET.fromstring(_fetch_bytes(url, ua=BROWSER_UA)).iter("item"))
        except Exception:
            items = []
        out = []
        for it in items[:cap]:
            title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "").strip()
            if "apiclick" in link:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
                link = (qs.get("url") or [link])[0]
            if title and link:
                out.append({"title": unescape(title), "link": link,
                            "ts": _pub_ms(it.findtext("pubDate") or "")})
        if out:
            PROVIDER_HITS["bing"] += 1
            return out
        time.sleep(0.8)
    return []

def _rss_items(root, cap, default_source, arc):
    """Normalize a Google/Bing-style RSS root into our candidate dicts (title/url/source/ts/arc),
    stripping the trailing ' - Source' Google appends to titles. Returns up to `cap` items."""
    out = []
    if root is None:
        return out
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if not title or not link:
            continue
        src_el = it.find("source")
        source = (src_el.text if (src_el is not None and src_el.text) else "")
        if source and title.endswith(" - " + source):
            title = title[: -(len(source) + 3)].strip()
        out.append({"title": unescape(title), "url": link, "source": source or default_source,
                    "ts": _pub_ms(it.findtext("pubDate") or ""), "arc": arc})
        if len(out) >= cap:
            break
    return out

_GDELT_LAST = [0.0]
def _gdelt_news(query, cap=25, when_days=7):
    """Third, INDEPENDENT provider: the GDELT DOC 2.0 API (a global news index, not Google or
    Bing infrastructure). This is the backstop so a simultaneous Google+Bing rate-limit still
    leaves a working source. No API key. Returns [{title,url,source,ts,arc}]; [] on any failure."""
    u = ("https://api.gdeltproject.org/api/v2/doc/doc?query=%s&mode=ArtList&format=json"
         "&maxrecords=%d&timespan=%dd&sort=DateDesc"
         % (urllib.parse.quote(query + " sourcelang:english"), min(max(cap, 1), 75), max(when_days, 1)))
    wait = _GNEWS_MIN_INTERVAL - (time.time() - _GDELT_LAST[0])
    if wait > 0:
        time.sleep(wait)
    _GDELT_LAST[0] = time.time()
    try:
        obj = json.loads(_fetch_bytes(u, ua=BROWSER_UA).decode("utf-8", "ignore") or "{}")
    except Exception:
        return []
    out = []
    for a in (obj.get("articles") or [])[:cap]:
        title = (a.get("title") or "").strip()
        link = (a.get("url") or "").strip()
        if not title or not link:
            continue
        ts = now_ms()
        try:
            dt = datetime.datetime.strptime(a.get("seendate") or "", "%Y%m%dT%H%M%SZ")
            ts = int(dt.replace(tzinfo=datetime.timezone.utc).timestamp() * 1000)
        except Exception:
            pass
        out.append({"title": unescape(title), "url": link,
                    "source": a.get("domain") or "", "ts": ts, "arc": "breaking"})
    if out:
        PROVIDER_HITS["gdelt"] += 1
    return out

_SEARCH_TOGGLE = [0]
def news_search(query, cap=25, when_days=7, arc="breaking"):
    """Keyword news search that tries INDEPENDENT providers in turn until one returns results:
    Google News and Bing News (order rotates each call to split load and avoid tripping either's
    rate limit), then GDELT as a final backstop. Returns normalized candidate dicts; the empty
    list only if ALL providers fail - the whole point is that a single provider outage no longer
    zeroes out a feeder."""
    def via_google():
        root = _gnews_get(GNEWS % urllib.parse.quote("%s when:%dd" % (query, when_days)))
        return _rss_items(root, cap, query, arc)
    def via_bing():
        return [{"title": r["title"], "url": r["link"], "source": "", "ts": r["ts"], "arc": arc}
                for r in _bing_news(query, cap=cap)]
    def via_gdelt():
        rows = _gdelt_news(query, cap=cap, when_days=when_days)
        for r in rows:
            r["arc"] = arc
        return rows
    google_first = (_SEARCH_TOGGLE[0] % 2 == 0)
    _SEARCH_TOGGLE[0] += 1
    order = ([via_google, via_bing] if google_first else [via_bing, via_google]) + [via_gdelt]
    for fn in order:
        try:
            got = fn()
        except Exception:
            got = []
        if got:
            return got
    return []

_SITE_TOGGLE = [0]   # round-robins each site: query to a primary provider (load split)
def _site_crawl(dom, when_days, cap):
    """Recent items for one domain from Google News or Bing (whichever is this query's primary
    this run), falling back to the other, then to GDELT as an independent final backstop so no
    single provider outage can zero out a domain. Returns [{title, link, source, ts}]."""
    google_first = (_SITE_TOGGLE[0] % 2 == 0)
    _SITE_TOGGLE[0] += 1
    def via_google():
        root = _gnews_get(GNEWS % urllib.parse.quote("site:%s when:%dd" % (dom, when_days)))
        if root is None:
            return None
        rows = []
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "").strip()
            if not title or not link:
                continue
            src_el = it.find("source")
            source = (src_el.text if (src_el is not None and src_el.text) else dom)
            if source and title.endswith(" - " + source):
                title = title[: -(len(source) + 3)].strip()
            rows.append({"title": unescape(title), "link": link, "source": source,
                         "ts": _pub_ms(it.findtext("pubDate") or "")})
        return rows
    def via_bing():
        b = _bing_news("site:%s" % dom, cap=cap + 5)
        return [{"title": r["title"], "link": r["link"], "source": dom, "ts": r["ts"]}
                for r in b] if b else None
    def via_gdelt():
        g = _gdelt_news("domainis:%s" % dom, cap=cap + 5, when_days=when_days)
        return [{"title": r["title"], "link": r["url"], "source": dom, "ts": r["ts"]}
                for r in g] if g else None
    first, second = (via_google, via_bing) if google_first else (via_bing, via_google)
    return first() or second() or via_gdelt() or []

def google_news_candidates(section):
    """Recent stories from this section's outlets. The per-domain load is SPLIT across two
    aggregators (Google News and Bing/MSN), each domain falling back to the other, so a
    rate-limit on one provider cannot wipe the page."""
    sites = DOMAINS.get(section) or []
    items, seen = [], set()
    for site in sites:
        for r in _site_crawl(site, 2, cap=12):
            if r["link"] in seen:
                continue
            seen.add(r["link"])
            items.append({"title": r["title"], "url": r["link"], "source": r["source"], "ts": r["ts"]})
    items.sort(key=lambda x: x["ts"], reverse=True)
    return items[:60]

DRUDGE_URL = "https://www.drudgereport.com/"
DRUDGE_BLOCK = ("drudgereport.com", "freestar", "apps.apple.com", "play.google.com",
                "mailto", "trends.google", "boxofficemojo", "thefutoncritic",
                "charts.youtube", "economist.com/interactive", "pressreader.com",
                "earthquake.usgs.gov", "zoom.earth", "apnews.com/projects",
                "reuters.com/news/archive", "news.sky.com/story")

RC_DOMAINS = {
    "main": ["realclearinvestigations.com", "realclearpolitics.com", "realclearpolicy.com",
             "realclearpolling.com"],
    "politics": ["realclearpolitics.com", "realclearpolicy.com", "realclearpolling.com",
                 "realclearinvestigations.com"],
    "world": ["realclearworld.com", "realcleardefense.com"],
    "markets": ["realclearmarkets.com", "realclearenergy.com"],
    "life-culture": ["realclearscience.com", "realclearhistory.com", "realcleareducation.com",
                     "realclearbooks.com", "realclearhealth.com", "realclearreligion.com"],
}

def _rc_is_repost(url):
    """True ONLY for a RealClear dated aggregation/repost page, where the date is the FIRST
    path segment (e.g. realclearpolitics.com/2026/08/09/slug.html) - a landing page pointing
    elsewhere. RealClear ORIGINALS live under /articles/2026/... and are kept. Scoped to
    realclear* domains so it never touches other outlets that use date-based URLs (NYT, WaPo)."""
    try:
        p = urllib.parse.urlparse(url or "")
        if "realclear" not in p.netloc.lower():
            return False
        return bool(re.match(r"/20\d\d/\d\d/\d\d/", p.path))
    except Exception:
        return False

def realclear_candidates(section, per_site=5):
    """RealClear ORIGINALS only (Investigations, staff pieces, the topical verticals).
    RealClear's dated repost pages are aggregation landing pages that point to an outside
    article, and RealClear blocks datacenter IPs so we can't resolve them to the original -
    so those are skipped. We never link a RealClear landing page, only genuine RC content."""
    items = []
    for dom in RC_DOMAINS.get(section, []):
        n = 0
        for r in _site_crawl(dom, 10, cap=per_site + 6):
            if _rc_is_repost(r["link"]):
                continue
            items.append({"title": r["title"], "url": r["link"], "source": r["source"],
                          "ts": r["ts"], "arc": "RealClear"})
            n += 1
            if n >= per_site:
                break
    return items

def drudge_candidates(limit=40):
    """Pull the links Drudge Report is currently featuring - a hand-curated human feed."""
    try:
        html = _fetch_bytes(DRUDGE_URL).decode("utf-8", "ignore")
    except Exception as e:
        print("    drudge fetch failed: %s" % e)
        return []
    items, seen = [], set()
    for m in re.finditer(r'<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.I | re.S):
        url = m.group(1).strip()
        text = unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        if not url.startswith("http"):
            continue
        low = url.lower()
        if any(b in low for b in DRUDGE_BLOCK):
            continue
        try:
            p = urllib.parse.urlparse(url)
        except Exception:
            continue
        if len(p.path.strip("/")) < 4 and not p.query:     # skip homepage/outlet-directory links
            continue
        t = re.sub(r"\.\.\.$", "", text.strip().strip("*").strip()).strip()
        if len(t) < 8 or len(t.split()) < 2:
            continue
        if url in seen:
            continue
        seen.add(url)
        # Attribute to the REAL outlet Drudge is linking to (e.g. The Hill), never "Drudge Report" -
        # these are other outlets' articles that Drudge merely featured. The hand-pick signal is kept
        # internal as "Editor's pick" so the word "Drudge" is never dangled in front of the model and
        # cannot leak into a headline or sublink as false attribution.
        items.append({"title": t, "url": url, "source": _outlet_name(url),
                      "ts": now_ms(), "arc": "Editor's pick"})
        if len(items) >= limit:
            break
    return items

def narrative_candidates(section):
    """Hunt the section's standing narrative arcs on a wide window so long-running stories,
    breadth, and oddity keep surfacing (open sourcing, not just the fixed outlet list)."""
    arcs = NARRATIVES.get(section) or []
    items, seen = [], set()
    for a in arcs:
        # Multi-provider search (Google -> Bing -> GDELT) so a single provider's rate-limit no
        # longer drops an arc. Deeper per-arc pull (10) so hot topics have enough for a full panel.
        for r in news_search(a["q"], cap=10, when_days=12, arc=a["arc"]):
            link = r.get("url")
            if not link or link in seen:
                continue
            seen.add(link)
            r["source"] = r.get("source") or a["arc"]
            items.append(r)
    return items

def topic_headlines(section, cap=26):
    """The most prominent stories right now from Google News' section TOPIC feed(s) - Google's
    cross-outlet aggregation, i.e. what the major sites are collectively leading with. Tagged
    'Top headlines' so the curator treats them as must-cover consensus, giving near-100% coverage
    of the day's big stories (space permitting)."""
    out, seen = [], set()
    for topic in SECTION_TOPICS.get(section, []):
        got = _rss_items(_gnews_get(GNEWS_TOPIC % topic), cap, "Top headlines", "Top headlines")
        if not got:
            # Google's topic feed is blocked/empty this run - fall back to a keyword search that
            # spans Google/Bing/GDELT so the day's consensus stories still surface.
            got = news_search(TOPIC_QUERY.get(topic, topic), cap=cap, when_days=3, arc="Top headlines")
        n = 0
        for r in got:
            link = r.get("url")
            if not link or link in seen:
                continue
            seen.add(link)
            r["source"] = r.get("source") or "Top headlines"
            r["arc"] = "Top headlines"
            out.append(r)
            n += 1
            if n >= cap:
                break
    return out

OPINION_DOMAINS = ["nationalreview.com", "thefederalist.com", "spectator.org", "reason.com",
    "thedispatch.com", "freebeacon.com", "city-journal.org", "commentarymagazine.com",
    "theamericanconservative.com", "washingtonexaminer.com",
    "thenation.com", "newrepublic.com", "motherjones.com", "vox.com", "slate.com", "jacobin.com",
    "theatlantic.com", "prospect.org", "currentaffairs.org",
    "quillette.com", "unherd.com", "spiked-online.com"]

def editorial_candidates(per_site=2):
    """Opinion/editorial pieces from clearly-leaning outlets (left + right). The outlet name is the
    label - a proxy for its lean. Used to attach editorials to major narratives on the main page."""
    items = []
    for dom in OPINION_DOMAINS:
        for r in _site_crawl(dom, 5, cap=per_site)[:per_site]:
            items.append({"title": r["title"], "url": r["link"], "source": r["source"],
                          "ts": r["ts"], "arc": "editorial"})
    return items

# Offbeat / "man bites dog" feeders for the main page - a reliable odd-news wire plus a few
# ironic-reversal searches. The point is surprising-but-true stories and counterintuitive reversals
# (an official pinning a medal on the soldier who yelled at him), not just tabloid "Florida man".
WEIRD_FEEDS = ["https://rss.upi.com/news/odd_news.rss"]   # UPI Odd News wire
WEIRD_QUERIES = [
    "odd OR bizarre OR \"strange but true\" OR unusual OR \"you won't believe\"",
    "ironic OR \"in an ironic twist\" OR \"you can't make this up\" OR \"much to the surprise\"",
    "\"world record\" OR \"against all odds\" OR \"caught on camera\" OR \"to everyone's surprise\"",
]

def weird_candidates(cap=16):
    """Offbeat, 'man bites dog' human-interest stories for the main page: surprising-but-true
    oddities and ironic reversals. A reliable odd-news wire (UPI) plus a few ironic-reversal
    searches, tagged arc='News of the Weird'. []-safe; capped so it SEASONS the page, not floods it."""
    out, seen = [], set()
    for u in WEIRD_FEEDS:
        try:
            got = _rss_items(ET.fromstring(_fetch_bytes(u, ua=BROWSER_UA, timeout=15)),
                             10, "UPI", "News of the Weird")
        except Exception as e:
            print("    weird feed failed:", str(e)[:70])
            got = []
        for r in got:
            if r["url"] in seen:
                continue
            seen.add(r["url"]); out.append(r)
    for q in WEIRD_QUERIES:
        for r in news_search(q, cap=6, when_days=4, arc="News of the Weird"):
            if r["url"] in seen:
                continue
            seen.add(r["url"]); out.append(r)
        if len(out) >= cap:
            break
    return out[:cap]

def _islive(title):
    return bool(re.search(r"live updates?|liveblog|live blog|^live[:\s]|: live$", (title or ""), re.I))

_SHORT_SOURCE = {"The Wall Street Journal": "WSJ", "Wall Street Journal": "WSJ", "BBC News": "BBC",
                 "The New York Times": "NYT", "The Washington Post": "Wash Post",
                 "Associated Press": "AP", "The Guardian": "Guardian", "National Review": "Natl Review",
                 "Sky News": "Sky News"}
def _clean_source(s):
    s = (s or "").strip()
    return _SHORT_SOURCE.get(s, s)

# ---- Coverage-driven narrative detection ------------------------------------
# The NARRATIVES arcs are hand-maintained and time-invariant: they fire every run
# whether or not the story is still hot. This detector is the opposite - it reads
# the live candidate pool, clusters stories by shared subject words, and scores
# each cluster by how many DISTINCT outlets are covering it (volume) and how fresh
# that coverage is (velocity). Clusters recompute every run, so a story whose
# coverage collapses simply stops forming a cluster and drops off on its own. A
# small persisted state file tracks each cluster's outlet count run-over-run to
# label it new / rising / steady / fading - the "rise and fall over time" signal.

NSTATE_PATH = os.path.join(ROOT, "narrative_state.json")
DETECT_MIN_OUTLETS = 3   # a cluster qualifies at this many distinct outlets...
DETECT_RISING_MIN = 2    # ...or this many if it is clearly fresh and rising/new
DETECT_MAX = 12          # cap how many detected narratives we hand the model
DETECTED = {}            # section -> last detected list (for metrics/dashboard)

def _load_nstate():
    try:
        with open(NSTATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def _save_nstate(state):
    try:
        with open(NSTATE_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except Exception as e:
        print("    narrative_state save failed: %s" % e)

def _stem(w):
    """Crude suffix strip so plurals/tenses cluster together (strike/strikes, war/wars)."""
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"           # stories -> story
    if w.endswith("ing") and len(w) > 5:
        return w[:-3]
    if w.endswith("ed") and len(w) > 4:
        return w[:-2]
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]                 # strikes -> strike, wars -> war (single -s only)
    return w

def _stemset(title):
    return set(_stem(w) for w in _sig(title))

def _cluster_label(word_counts):
    """Readable narrative name from a cluster's most common RAW significant words."""
    top = [w for w, _ in word_counts.most_common(3)]
    return " ".join(w.capitalize() for w in top) or "Emerging story"

def _ov_strong(a, b):
    """Do two stemmed word-sets overlap enough to be the same subject?"""
    ov = len(a & b)
    return ov >= 3 or (ov >= 2 and ov / max(1, min(len(a), len(b))) >= 0.5)

def detect_narratives(cands, section, persist=True):
    """Cluster the candidate pool and rank clusters by coverage volume + freshness.
    Returns (detected, id2cluster): `detected` is a list of narrative dicts sorted
    strongest-first; `id2cluster` maps a candidate's index -> its cluster label.

    Clustering is stem-based with an agglomerative merge pass so vocabulary drift
    (singular/plural, tense) does not fragment one story into several. Trend is
    computed by matching each cluster to the most-overlapping entry from the prior
    run's state (not an exact key), so a growing story keeps its identity and reads
    as 'rising' rather than resetting to 'new'."""
    from collections import Counter
    now = now_ms()
    clusters = []
    for i, c in enumerate(cands):
        stem = _stemset(c.get("title"))
        if not stem:
            continue
        best, best_ov = None, 0
        for cl in clusters:
            ov = len(stem & cl["stem"])
            if ov > best_ov:
                best, best_ov = cl, ov
        if best is not None and _ov_strong(stem, best["stem"]):
            best["stem"] |= stem
            best["words"].update(_sig(c.get("title")))
            best["members"].append(i)
            best["outlets"].add(_clean_source(c.get("source")) or "?")
            best["ts"].append(c.get("ts") or 0)
        else:
            clusters.append({"stem": set(stem), "words": Counter(_sig(c.get("title"))),
                             "members": [i], "outlets": {(_clean_source(c.get("source")) or "?")},
                             "ts": [c.get("ts") or 0]})
    # Agglomerative merge pass: fold together clusters that ended up describing the
    # same subject (first-match greedy can seed near-duplicate clusters).
    merged = True
    while merged:
        merged = False
        for a in range(len(clusters)):
            for b in range(a + 1, len(clusters)):
                if _ov_strong(clusters[a]["stem"], clusters[b]["stem"]):
                    clusters[a]["stem"] |= clusters[b]["stem"]
                    clusters[a]["words"].update(clusters[b]["words"])
                    clusters[a]["members"] += clusters[b]["members"]
                    clusters[a]["outlets"] |= clusters[b]["outlets"]
                    clusters[a]["ts"] += clusters[b]["ts"]
                    del clusters[b]
                    merged = True
                    break
            if merged:
                break

    # Trend is a DAY-OVER-DAY signal, so the comparison baseline advances at most
    # once per calendar day. A story does not meaningfully rise or fall between two
    # runs a few hours apart; comparing intra-day would just read "steady". So we
    # always cluster/score the live pool (the page needs current narratives every
    # run), but we only roll the baseline forward when the day changes. Extra runs
    # the same day keep measuring trend against yesterday, undisturbed.
    today = datetime.date.today().isoformat()
    state = _load_nstate() if persist else {}
    sec = state.get(section)
    if isinstance(sec, list):     # migrate legacy list format -> treat as baseline
        sec = {"asOf": None, "baseline": sec, "current": sec}
    sec = sec or {"asOf": None, "baseline": [], "current": []}
    same_day = (sec.get("asOf") == today)
    # same day -> compare against the frozen baseline; new day -> yesterday's latest
    # snapshot ("current") becomes today's baseline.
    baseline = (sec.get("baseline") if same_day else sec.get("current")) or sec.get("baseline") or []
    prior = [dict(p) for p in baseline]
    for p in prior:
        p["_stem"] = set(p.get("stem", []))
        p["_matched"] = False

    detected, id2cluster, next_state = [], {}, []
    for cl in clusters:
        outlets = len([o for o in cl["outlets"] if o and o != "?"]) or len(cl["members"])
        size = len(cl["members"])
        recents = [t for t in cl["ts"] if t]
        fresh_frac = (sum(1 for t in recents if now - t < 24 * 3600 * 1000) /
                      max(1, len(recents)))
        newest_h = (now - max(recents)) / 3600000.0 if recents else 999
        label = _cluster_label(cl["words"])
        top_stem = sorted(cl["stem"])[:10]
        # match to the most-overlapping prior narrative
        match, match_ov = None, 0
        for p in prior:
            if p["_matched"]:
                continue
            ov = len(cl["stem"] & p["_stem"])
            if ov > match_ov and _ov_strong(cl["stem"], p["_stem"]):
                match, match_ov = p, ov
        if match is None:
            trend = "new"
            first, peak = now, outlets
        else:
            match["_matched"] = True
            prev_outlets = match.get("outlets", 0)
            first = match.get("first", now)
            peak = max(match.get("peak", 0), outlets)
            if outlets > prev_outlets:
                trend = "rising"
            elif outlets <= max(1, prev_outlets * 0.5) or fresh_frac < 0.25:
                trend = "fading"
            else:
                trend = "steady"
        next_state.append({"stem": top_stem, "outlets": outlets, "peak": peak,
                           "first": first, "last": now, "label": label})
        qualifies = outlets >= DETECT_MIN_OUTLETS or (
            outlets >= DETECT_RISING_MIN and trend in ("rising", "new") and fresh_frac >= 0.5)
        if not qualifies:
            continue
        score = (outlets * 2 + fresh_frac * 3 + (2 if trend in ("rising", "new") else 0)
                 - (3 if trend == "fading" else 0) + (1 if newest_h < 12 else 0))
        detected.append({"label": label, "outlets": outlets, "size": size, "trend": trend,
                         "fresh": round(fresh_frac, 2), "score": round(score, 1),
                         "members": cl["members"]})
        for idx in cl["members"]:
            id2cluster[idx] = label
    # short memory: carry forward prior narratives that missed this run but were
    # seen in the last 4 days, so a one-cycle dip does not reset their trend; prune
    # anything older so the state file stays small and stories fade out for good.
    cutoff = now - 4 * 24 * 3600 * 1000
    for p in prior:
        if not p["_matched"] and p.get("last", 0) >= cutoff:
            next_state.append({k: p[k] for k in ("stem", "outlets", "peak", "first", "last", "label")})
    detected.sort(key=lambda d: d["score"], reverse=True)
    detected = detected[:DETECT_MAX]
    if persist:
        # "current" refreshes every run (it becomes tomorrow's baseline); "baseline"
        # only rolls forward on a new day, so the once-per-day trend check is stable.
        new_baseline = (sec.get("baseline") or []) if same_day else baseline
        state[section] = {"asOf": today, "baseline": new_baseline, "current": next_state}
        _save_nstate(state)
    return detected, id2cluster


NTB_FEED = "https://notthebee.com/feed"

def notthebee_pick(section="main", n=2):
    """Up to n Not the Bee NEWS stories (never Op-eds / opinion), ranked by relevance to
    this section's standing narrative arcs - so the page can feature about one per day on
    average, preferring the ones that advance a long-running narrative."""
    try:
        root = ET.fromstring(_fetch_bytes(NTB_FEED, ua=BROWSER_UA, timeout=20))
    except Exception as e:
        print("    not the bee feed failed:", str(e)[:70])
        return []
    arc_kw = set()
    for a in NARRATIVES.get(section, []):
        arc_kw |= _sig(a.get("q", ""))
    scored = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if not title or not link:
            continue
        if title.lower().startswith("op-ed") or "/takes/" in link:   # opinion - skip
            continue
        rel = len(_sig(title) & arc_kw)
        scored.append((rel, _pub_ms(it.findtext("pubDate") or ""), title, link))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)   # arc-relevance first, then freshness
    return [{"title": unescape(t), "url": l, "source": "Not the Bee", "ts": ts,
             "arc": "Not the Bee pick"} for rel, ts, t, l in scored[:n]]

def _recent_hero_headlines(section, days=4):
    """Hero headlines from the last few days' archived snapshots, so the model can avoid
    repeating a headline or its angle day after day."""
    out = []
    base = os.path.join(ROOT, "archive")
    fname = "main.json" if section == "main" else "%s.json" % section
    for i in range(1, days + 1):
        d = (datetime.date.today() - datetime.timedelta(days=i)).isoformat()
        try:
            with open(os.path.join(base, d, fname), encoding="utf-8") as fh:
                h = ((json.load(fh).get("hero") or {}).get("headline") or "").strip()
            if h:
                out.append((d, h))
        except Exception:
            continue
    return out

# Curation output budget. We ASK for a very large max_tokens so the model's reasoning PLUS the
# full JSON answer both fit and the response never truncates (the cause of the politics/world
# 'stop=max_tokens' failures). max_tokens is the model's PER-RESPONSE output ceiling (a hard model
# limit, unrelated to account usage). If we ask for more than a model allows, the API says what the
# real ceiling is - we read it from the error and cache it, so we always run at the highest value
# the model permits and NEVER fail merely for asking too much. Override with env CURATE_MAXTOK.
_CURATE_MAXTOK = [int(os.environ.get("CURATE_MAXTOK", "64000") or 64000)]

def _output_cap_from_error(e):
    """If an API error is complaining that max_tokens is too large, return the real ceiling. Works
    across phrasings ('64000 > 32000', 'must be <= 8192', 'maximum ... is 16384') by taking the
    largest plausible number in the message that is below what we asked for."""
    s = str(e)
    if "max_tokens" not in s and "output tokens" not in s:
        return None
    nums = [int(x) for x in re.findall(r"\d{3,7}", s)]
    below = [n for n in nums if 256 <= n < _CURATE_MAXTOK[0]]
    return max(below) if below else None

def _curate_stream(client, model, system, msgs):
    """Streamed curation call at the largest allowed max_tokens. Returns (text, final_message).
    Auto-lowers and retries once if the model's output ceiling is below what we asked."""
    while True:
        try:
            parts = []
            with client.messages.stream(model=model, max_tokens=_CURATE_MAXTOK[0],
                                        system=system, messages=msgs) as st:
                for chunk in st.text_stream:
                    parts.append(chunk)
                try:
                    fm = st.get_final_message()
                except Exception:
                    fm = None
            return "".join(parts), fm
        except Exception as e:
            cap = _output_cap_from_error(e)
            if cap and cap < _CURATE_MAXTOK[0]:
                print("    model output ceiling is %d; lowering max_tokens and retrying" % cap)
                _CURATE_MAXTOK[0] = cap
                continue
            raise

def _curate_create(client, model, system, msgs):
    """Non-streaming curation call at the largest allowed max_tokens. Returns (text, message)."""
    while True:
        try:
            msg = client.messages.create(model=model, max_tokens=_CURATE_MAXTOK[0],
                                         system=system, messages=msgs)
            return "".join((getattr(b, "text", "") or "") for b in msg.content), msg
        except Exception as e:
            cap = _output_cap_from_error(e)
            if cap and cap < _CURATE_MAXTOK[0]:
                print("    model output ceiling is %d; lowering max_tokens and retrying" % cap)
                _CURATE_MAXTOK[0] = cap
                continue
            raise

# ============================ TRENDING / ATTENTION SIGNAL ============================
# A second axis on top of our frequency ranking: "what is getting outsized attention right now."
# Now a PRIMARY DRIVER of lead/top-story selection (not just a miss-catcher): the page should lead
# with the biggest, most-talked-about breaking stories, so these attention candidates go in FIRST and
# at a larger slice. Every item is tagged arc="Trending" and folded into the candidate pool; the
# model is told to WEIGHT them heavily for the hero and top stories but still only include ones that
# are genuinely newsworthy and section-appropriate (avoid slop). Reputable sources only, and everything still
# runs through the normal suppression filter. All fetchers fail safe (return [] on any error), so
# a source being down or changing shape can never break or empty a page.

# memeorandum = algorithmic "what everyone's talking about" (US politics/general). Its RSS item
# link is usually a memeorandum permalink, so we extract the real outlet article URL instead.
MEMEO_FEEDS = {
    "main":     ["https://www.memeorandum.com/feed.xml"],
    "politics": ["https://www.memeorandum.com/feed.xml"],
    "world":    ["https://www.memeorandum.com/feed.xml"],
    # (Techmeme https://www.techmeme.com/feed.xml is an easy future add for markets/life-culture.)
}

def _memeorandum(url):
    """Parse a memeorandum/techmeme RSS river into candidate dicts, resolving each item to the
    ORIGINATING outlet's article (never a memeorandum/techmeme permalink). Fail-safe: [] on error."""
    try:
        root = ET.fromstring(_fetch_bytes(url, ua=BROWSER_UA))
    except Exception:
        return []
    out = []
    for it in root.iter("item"):
        title = re.sub(r"<[^>]+>", "", (it.findtext("title") or "")).strip()
        link = (it.findtext("link") or "").strip()
        article = ""
        if link.startswith("http") and "memeorandum.com" not in link and "techmeme.com" not in link:
            article = link
        if not article:   # otherwise pull the first EXTERNAL href out of the item description
            for m in re.finditer(r'href="(https?://[^"]+)"', it.findtext("description") or ""):
                u = m.group(1)
                if "memeorandum.com" in u or "techmeme.com" in u:
                    continue
                article = u
                break
        if not title or not article:
            continue
        out.append({"title": unescape(title), "url": article, "source": _outlet_name(article),
                    "ts": _pub_ms(it.findtext("pubDate") or ""), "arc": "Trending"})
    return out

# NYT "section" value -> our section. A reader-attention signal (what NYT readers are actually
# viewing/sharing/emailing), mapped so each of our pages gets its own relevant trending items.
NYT_SECTION_MAP = {
    "World": "world", "Business Day": "markets", "Business": "markets", "Your Money": "markets",
    "Technology": "markets", "Sports": "sports", "Politics": "politics", "U.S.": "politics",
    "Arts": "life-culture", "Movies": "life-culture", "Books": "life-culture", "Food": "life-culture",
    "Travel": "life-culture", "Style": "life-culture", "T Magazine": "life-culture",
    "T:_Style": "life-culture", "Science": "life-culture", "Health": "life-culture", "Well": "life-culture",
    "Magazine": "life-culture", "Theater": "life-culture", "Real Estate": "life-culture",
}

_NYT_CACHE = [None]
def _nyt_most_popular():
    """NYT Most Popular - viewed + shared + emailed over the last day. Needs env NYT_API_KEY;
    returns [] (silently skips) if the key is absent or on any error. Cached once per run so all
    six sections share a single set of API calls."""
    if _NYT_CACHE[0] is not None:
        return _NYT_CACHE[0]
    key = os.environ.get("NYT_API_KEY")
    if not key:
        _NYT_CACHE[0] = []
        return []
    items, seen = [], set()
    for kind in ("viewed", "shared", "emailed"):
        u = ("https://api.nytimes.com/svc/mostpopular/v2/%s/1.json?api-key=%s"
             % (kind, urllib.parse.quote(key)))
        try:
            obj = json.loads(_fetch_bytes(u, ua=BROWSER_UA).decode("utf-8", "ignore") or "{}")
        except Exception:
            obj = {}
        for a in (obj.get("results") or []):
            link = (a.get("url") or "").strip()
            title = (a.get("title") or "").strip()
            if not link or not title or link in seen:
                continue
            seen.add(link)
            items.append({"title": unescape(title), "url": link, "source": "NY Times",
                          "ts": now_ms(), "arc": "Trending", "nyt_section": a.get("section") or ""})
        time.sleep(0.3)
    _NYT_CACHE[0] = items
    return items

def trending_candidates(section):
    """Assemble the section's trending/attention candidates (memeorandum + NYT Most Popular),
    tagged arc='Trending'. main gets everything; the other sections get only items that map to
    them. A PRIMARY attention signal - fed into the pool FIRST and weighted heavily for the lead."""
    out, seen = [], set()
    for u in MEMEO_FEEDS.get(section, []):
        for r in _memeorandum(u):
            if r["url"] in seen:
                continue
            seen.add(r["url"])
            out.append(r)
    for r in _nyt_most_popular():
        mapped = NYT_SECTION_MAP.get(r.get("nyt_section", ""), "main")
        if section != "main" and mapped != section:
            continue
        if r["url"] in seen:
            continue
        seen.add(r["url"])
        out.append({k: v for k, v in r.items() if k != "nyt_section"})
    return out

# ----------------------------------------------------------------------------------------------
# STORY-IMPORTANCE / "HEAT" SIGNALS
# ----------------------------------------------------------------------------------------------
# The engine's older importance signals (cross-outlet frequency, memeorandum + NYT-most-popular,
# narrative clustering) all skew establishment and never directly measure what people are actually
# searching, discussing, or clicking. These feeds add that: Reddit engagement, Google trending
# searches, and our OWN readers' click data (GA4). They roll up into a per-candidate `heat` score
# surfaced to the model, so lead selection is explicitly importance-ranked. EVERY feed is
# fail-safe: a slow, blocked, or missing source just omits its contribution and never delays or
# breaks a run.

def _norm_url(u):
    """Scheme/host/path-only normalized form of a URL, for cross-feed matching."""
    try:
        p = urllib.parse.urlparse((u or "").strip())
        return p.netloc.lower().replace("www.", "") + (p.path or "").rstrip("/").lower()
    except Exception:
        return (u or "").strip().lower()

# --- Reddit (engagement: what's drawing discussion/upvotes right now) -------------------------
REDDIT_SUBS = {
    "main":         ["politics", "news", "Conservative"],
    "politics":     ["politics", "Conservative", "moderatepolitics"],
    "world":        ["worldnews", "geopolitics"],
    "markets":      ["Economics", "business", "stocks"],
    "sports":       ["sports", "nfl", "CFB"],
    "life-culture": ["entertainment", "movies", "science"],
}
_REDDIT_CACHE = {}
_REDDIT_OK = [True]   # flips off after the first block/timeout so one bad IP doesn't stall the run
_REDDIT_UA = "web:duncanreport.com:v1.0 (news aggregator; contact via duncanreport.com)"
_REDDIT_TOKEN = [None]   # cached app-only OAuth bearer token (None=untried, ""=unavailable)

def _reddit_token():
    """App-only (client_credentials) OAuth token. Reddit 403s datacenter IPs on the public .json
    endpoint, but the OAuth API works from servers. Needs env REDDIT_CLIENT_ID + REDDIT_CLIENT_SECRET
    (a free Reddit 'script' app - no user account/password). Returns '' if unavailable. []-safe."""
    if _REDDIT_TOKEN[0] is not None:
        return _REDDIT_TOKEN[0]
    cid = os.environ.get("REDDIT_CLIENT_ID")
    sec = os.environ.get("REDDIT_CLIENT_SECRET")
    if not cid or not sec:
        _REDDIT_TOKEN[0] = ""
        return ""
    try:
        import base64
        auth = base64.b64encode(("%s:%s" % (cid, sec)).encode()).decode()
        req = urllib.request.Request(
            "https://www.reddit.com/api/v1/access_token",
            data=b"grant_type=client_credentials",
            headers={"Authorization": "Basic %s" % auth, "User-Agent": _REDDIT_UA})
        with urllib.request.urlopen(req, timeout=8) as r:
            tok = (json.loads(r.read().decode("utf-8", "ignore")) or {}).get("access_token") or ""
        _REDDIT_TOKEN[0] = tok
    except Exception:
        _REDDIT_TOKEN[0] = ""
    return _REDDIT_TOKEN[0]

def _reddit_sub(sub):
    """Top 'hot' external-link posts for one subreddit as [{title,url,score}]. Cached once per run.
    []-safe; the first failure disables Reddit for the rest of the run (datacenter IPs get blocked)."""
    if sub in _REDDIT_CACHE:
        return _REDDIT_CACHE[sub]
    if not _REDDIT_OK[0]:
        _REDDIT_CACHE[sub] = []
        return []
    out = []
    try:
        # Prefer the OAuth API (works from datacenter IPs when app creds are set); fall back to the
        # public .json endpoint (usually 403s from CI, but free for anyone who skips the app setup).
        tok = _reddit_token()
        sq = urllib.parse.quote(sub)
        if tok:
            req = urllib.request.Request(
                "https://oauth.reddit.com/r/%s/hot?limit=25&raw_json=1" % sq,
                headers={"Authorization": "bearer %s" % tok, "User-Agent": _REDDIT_UA})
            with urllib.request.urlopen(req, timeout=8) as r:
                obj = json.loads(r.read().decode("utf-8", "ignore") or "{}")
        else:
            u = "https://www.reddit.com/r/%s/hot.json?limit=25&raw_json=1" % sq
            obj = json.loads(_fetch_bytes(u, ua=_REDDIT_UA, timeout=8).decode("utf-8", "ignore") or "{}")
        for ch in (obj.get("data", {}).get("children") or []):
            d = ch.get("data") or {}
            if d.get("stickied") or d.get("is_self"):
                continue
            title = (d.get("title") or "").strip()
            link = (d.get("url_overridden_by_dest") or d.get("url") or "").strip()
            if title and link.startswith("http") and "reddit.com" not in link:
                out.append({"title": unescape(title), "url": link, "score": int(d.get("score") or 0)})
    except Exception:
        _REDDIT_OK[0] = False   # Reddit is blocking/timing out on this IP; stop hammering it
        out = []
    _REDDIT_CACHE[sub] = out
    return out

def reddit_signal(section):
    """This section's Reddit engagement: a normalized-URL set and scored title signatures."""
    posts = []
    for sub in REDDIT_SUBS.get(section, REDDIT_SUBS["main"]):
        posts += _reddit_sub(sub)
    urls = set(_norm_url(p["url"]) for p in posts)
    sigs = [(_heat_sig(p["title"]), p["score"]) for p in posts if p["title"]]
    return urls, sigs

# --- Google Trends (search demand: what people are actively searching) ------------------------
_TRENDS_CACHE = [None]

def google_trends():
    """US trending-search terms (Google Trends RSS) as _sig() signatures. Best-effort: short
    timeout, []-safe - a slow or blocked Trends endpoint never delays a run."""
    if _TRENDS_CACHE[0] is not None:
        return _TRENDS_CACHE[0]
    sigs = []
    try:
        root = ET.fromstring(_fetch_bytes(
            "https://trends.google.com/trending/rss?geo=US", ua=BROWSER_UA, timeout=10))
        for it in root.iter("item"):
            t = (it.findtext("title") or "").strip()
            if t:
                sigs.append(_heat_sig(t))
    except Exception:
        sigs = []
    _TRENDS_CACHE[0] = sigs
    return sigs

# --- GA4 (our OWN readers: which outbound stories they actually clicked) -----------------------
# Dormant until the user sets BOTH env secrets: GA4_PROPERTY_ID (the numeric property id) and
# GA4_CREDENTIALS_JSON (a service-account key - raw JSON or a path to the file). Also requires the
# google-analytics-data package (add it to the pip install line in publish.yml). Reads GA4's
# enhanced-measurement outbound 'click' events (dimension linkUrl) over the last few days, i.e. the
# exact story links our readers chose. No-op (returns empty) without the secrets or the package.
_GA4_CACHE = [None]

def ga4_signal():
    """(url_set, [(slug_sig, clicks)]) of the stories OUR readers clicked most recently. []-safe."""
    if _GA4_CACHE[0] is not None:
        return _GA4_CACHE[0]
    empty = (set(), [])
    prop = os.environ.get("GA4_PROPERTY_ID")
    cred = os.environ.get("GA4_CREDENTIALS_JSON")
    if not prop or not cred:
        _GA4_CACHE[0] = empty
        return empty
    try:
        from google.analytics.data_v1beta import BetaAnalyticsDataClient
        from google.analytics.data_v1beta.types import (
            RunReportRequest, Dimension, Metric, DateRange, Filter, FilterExpression)
        from google.oauth2 import service_account
        info = json.loads(cred) if cred.strip().startswith("{") else json.load(open(cred))
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/analytics.readonly"])
        client = BetaAnalyticsDataClient(credentials=creds)
        resp = client.run_report(RunReportRequest(
            property="properties/%s" % prop,
            dimensions=[Dimension(name="linkUrl")],
            metrics=[Metric(name="eventCount")],
            date_ranges=[DateRange(start_date="3daysAgo", end_date="today")],
            dimension_filter=FilterExpression(filter=Filter(
                field_name="eventName",
                string_filter=Filter.StringFilter(value="click"))),
            limit=100))
        urls, sigs = set(), []
        for row in resp.rows:
            u = row.dimension_values[0].value
            cnt = int(row.metric_values[0].value or 0)
            if not u or not u.startswith("http"):
                continue
            urls.add(_norm_url(u))
            slug = (urllib.parse.urlparse(u).path or "").replace("-", " ").replace("/", " ")
            sigs.append((_heat_sig(slug), cnt))
        out = (urls, sigs)
    except Exception as e:
        print("    ga4 signal unavailable (%s)" % str(e)[:90])
        out = empty
    _GA4_CACHE[0] = out
    return out

def _heat_sig(text):
    """Signature for heat matching: _sig() PLUS short ALL-CAPS acronyms (NFL, GOP, FBI, CFB, UFC,
    GDP...) that _sig drops for being <=3 chars. Those acronyms are exactly the distinctive tokens
    that decide whether a trending/engagement item is the SAME subject, so heat keeps them."""
    sig = set(_sig(text))
    for tok in re.findall(r"\b[A-Z]{2,4}\b", text or ""):
        low = tok.lower()
        if low not in _STOP:
            sig.add(low)
    return sig

def compute_heat(cands, section):
    """Attach an integer c['heat'] (0-100) to every candidate: a composite importance estimate from
    (a) cross-outlet frequency inside the live pool, (b) presence on the trending/most-read feeds,
    and (c) live engagement - Reddit discussion, Google trending searches, and our own GA4 reader
    clicks. Surfaced to the model so lead selection is importance-ranked. Fully fail-safe: any feed
    error just omits its contribution, and heat defaults to 0 - it can never break a run."""
    try:
        red_urls, red_sigs = reddit_signal(section)
    except Exception:
        red_urls, red_sigs = set(), []
    try:
        tr_sigs = google_trends()
    except Exception:
        tr_sigs = []
    try:
        ga_urls, ga_sigs = ga4_signal()
    except Exception:
        ga_urls, ga_sigs = set(), []

    csigs = [_heat_sig(c.get("title", "")) for c in cands]

    # (a) cross-outlet frequency: how many DISTINCT outlets in the pool cover the same subject.
    # LEAN-AWARE on the political pages: the candidate pool skews establishment/left, so a story the
    # RIGHT (or LEFT) is covering heavily looks under-covered by a raw outlet count. So we count each
    # side separately and let heavy coverage by EITHER side alone trigger major-story heat - one side
    # going big on a story is enough, even if the other side ignores it. (The 50/50 balance + both-
    # sides rules then ensure we actually cover it from both perspectives.)
    lean_aware = section in ("main", "politics", "world")
    def _freq_points(total, oneside):
        # ABSOLUTE frequency points (0..40), so importance does NOT depend on whichever story the
        # lopsided pool happens to cover most. Broad cross-outlet coverage scores on `total`; on the
        # political pages, heavy coverage by a SINGLE side scores on `oneside` INDEPENDENTLY - so a
        # right-driven story carried by 3-4 right outlets reads as MAJOR even if the left ignores it
        # (and vice-versa), instead of being halved by the left-heavy pool.
        pts = min(40, total * 7)                    # 1->7, 2->14, ... 6+->40
        if lean_aware and oneside >= 2:
            pts = max(pts, 40 if oneside >= 3 else 28)   # one side heavy = major on its own
        return pts
    freqs = []
    for i, c in enumerate(cands):
        si = csigs[i]
        leans = {}   # distinct domain -> its lean ('L'/'R'/'ind'/None)
        if si:
            own = _regdom(c.get("url", ""))
            if own:
                leans[own] = _story_lean(c.get("url", ""))
            for j, cj in enumerate(cands):
                if i == j:
                    continue
                sj = csigs[j]
                inter = len(si & sj)
                if inter >= 3 or (inter >= 2 and inter / max(1, min(len(si), len(sj))) >= 0.5):
                    d = _regdom(cj.get("url", ""))
                    if d:
                        leans.setdefault(d, _story_lean(cj.get("url", "")))
        total = len(leans)
        oneside = max(sum(1 for v in leans.values() if v == "L"),
                      sum(1 for v in leans.values() if v == "R")) if leans else 0
        freqs.append(_freq_points(total, oneside))

    for i, c in enumerate(cands):
        si = csigs[i]
        heat = 0
        heat += freqs[i]                                  # (a) frequency -> 0..40 (absolute points)
        if c.get("arc") == "Trending":                    # (b) already on an attention feed -> +20
            heat += 20
        nu = _norm_url(c.get("url", ""))
        if nu and nu in red_urls:                         # (c1) Reddit, by URL
            heat += 25
        elif si:                                          #      or by title match, scaled by upvotes
            best = 0
            for rsig, rscore in red_sigs:
                inter = len(si & rsig)
                if rsig and inter >= 2 and inter / max(1, min(len(si), len(rsig))) >= 0.5:
                    best = max(best, 10 + min(15, rscore // 2000))
            heat += best
        if si:                                            # (c2) Google trending searches -> +15
            for tsig in tr_sigs:
                # a 1-2 word trend (usually a name/place) counts on a single distinctive overlap;
                # longer trend phrases need a 2-word overlap to avoid spurious matches
                if tsig and (len(tsig & si) >= 2 or (len(tsig) <= 2 and (tsig & si))):
                    heat += 15
                    break
        if nu and nu in ga_urls:                          # (c3) our readers clicked this exact story
            heat += 20
        elif si:                                          #      or clicked a very similar one
            for gsig, _gc in ga_sigs:
                if gsig and len(gsig & si) >= 2:
                    heat += 10
                    break
        c["heat"] = min(100, heat)

def curate_live(section):
    from anthropic import Anthropic
    client = Anthropic()
    breaking = google_news_candidates(section)
    for c in breaking:
        c.setdefault("arc", "breaking")
    tops = topic_headlines(section)          # the day's cross-outlet consensus big stories
    arcs = narrative_candidates(section)
    trending = trending_candidates(section)  # attention axis: catch a missed or big breaking subject
    drudge = drudge_candidates() if section == "main" else []
    realclear = realclear_candidates(section)
    editorials = editorial_candidates() if section == "main" else []
    ntb = notthebee_pick(section) if section == "main" else []
    weird = weird_candidates() if section == "main" else []   # 'man bites dog' seasoning for main
    espn = sports_news_candidates() if section == "sports" else []  # real games (ESPN+CBS+Yahoo+NBC)
    cands, seen = [], set()
    for c in (trending[:40] + espn[:60] + tops[:26] + ntb + weird[:16] + realclear[:18] + editorials[:24] + drudge[:28] + arcs[:45] + breaking[:45]):
        if c["url"] in seen:
            continue
        seen.add(c["url"])
        cands.append(c)
    cands = [c for c in cands if not _suppressed(c.get("url"), c.get("title")) and _is_story_url(c.get("url"))]
    for c in cands:
        c["live"] = _islive(c.get("title"))
    cands = cands[:150]   # bigger pool so heavily-covered topics have the depth for a full panel
    if not cands:
        raise ValueError("no Google News candidates for %s" % section)
    _LAST_POOL[section] = cands   # stash the pool so the post-merge balance step can draw right from it
    # Per-section source tally for the health log: how much each feeder contributed this run, and
    # whether the Trending signal (memeorandum + NYT Most Popular) actually fired. Non-fatal ("_").
    _tr_nyt = sum(1 for c in trending if c.get("source") == "NY Times")
    STATUS["_src_" + section] = (
        "pool=%d | topheadlines=%d outletcrawl=%d narratives=%d trending=%d(memeo=%d,nyt=%d) realclear=%d%s"
        % (len(cands), len(tops), len(breaking), len(arcs), len(trending),
           len(trending) - _tr_nyt, _tr_nyt, len(realclear),
           (" drudge=%d editorials=%d notthebee=%d weird=%d" % (len(drudge), len(editorials), len(ntb), len(weird))
            if section == "main" else (" sportsnews=%d" % len(espn) if section == "sports" else ""))))
    print("  sources[%s]: %s" % (section, STATUS["_src_" + section]))
    # Coverage-driven narrative detection: cluster the live pool by subject and
    # score by distinct-outlet volume + freshness. Relabel emergent members (those
    # arriving as loose 'breaking' items) with their detected cluster name so the
    # pool's arc tags reflect what the press is actually driving this cycle.
    detected, id2cluster = detect_narratives(cands, section)
    DETECTED[section] = detected
    for i, c in enumerate(cands):
        lab = id2cluster.get(i)
        if lab and c.get("arc", "breaking") == "breaking":
            c["arc"] = lab
    # Attach a per-candidate importance/"heat" score (cross-outlet frequency + trending feeds +
    # Reddit/Google-Trends/GA4 engagement). Surfaced in the candidate JSON so lead selection is
    # importance-ranked. Fully fail-safe - never delays or breaks a run.
    try:
        compute_heat(cands, section)
    except Exception as e:
        print("    heat scoring skipped (%s)" % str(e)[:80])
        for c in cands:
            c.setdefault("heat", 0)
    _hot = sorted((c.get("heat", 0) for c in cands), reverse=True)[:5]
    STATUS["_heat_" + section] = "top heat: %s | reddit=%s trends=%d" % (
        _hot, "on" if _REDDIT_OK[0] else "blocked", len(_TRENDS_CACHE[0] or []))
    print("  heat[%s]: %s" % (section, STATUS["_heat_" + section]))
    # by_id and the candidate JSON are (re)built per attempt in the curation loop below, so the
    # pool can shrink on a retry. Nothing outside that loop needs them here.
    today = datetime.date.today().isoformat()
    editorial = ""
    if NARRATIVES.get(section):
        arc_names = ", ".join(a["arc"] for a in NARRATIVES[section])
        editorial = (
            "\n\n===== EDITORIAL DIRECTION (Drudge-style) =====\n"
            "Each candidate has an 'arc' tag naming the long-running narrative it belongs to "
            "('breaking' = fresh top-of-outlet news; 'Top headlines' = what the major sites are "
            "collectively leading with right now; 'Trending' = a story drawing outsized attention "
            "right now, from a news aggregator or a major outlet's most-read list - use these as a "
            "safety net to CATCH A BIG BREAKING STORY or a worthwhile subject the rest of the pool "
            "missed. Promote a 'Trending' item only if it is genuinely newsworthy and fits this "
            "section; never let it crowd out the majors, and never include low-quality clickbait or "
            "slop just because it is trending).\n"
            "- COVER THE MAJORS FIRST (most important rule): the page must NOT miss a story that the "
            "major outlets are all covering. FIRST guarantee coverage of every genuinely big story - "
            "the 'Top headlines' candidates, and any subject carried by 3+ different major outlets. Aim "
            "for near-100%% coverage of what the major news sites are leading with today, limited only "
            "by the space available. Missing a story that's all over the major sites is the WORST "
            "failure; a reader coming from ESPN, CBS, or the front page of a major site should find our "
            "coverage of the day's big stories essentially complete. THEN use the remaining slots for "
            "breadth and personality so the page isn't a sterile clone:\n"
            "- BREADTH: after the majors are covered, span many DIFFERENT subjects; do not let one story "
            "dominate the page. Pull across these arcs: %s.\n"
            "- GROUPING: when several DISTINCT stories cover the same subject, controversy, or event "
            "(for example a FIFA/UEFA dispute, a coaching saga, or a niche-sport storyline), collect "
            "them into ONE titled narrative panel instead of scattering them across the columns - "
            "especially for smaller sports. This differs from the no-duplicates rule: never repeat the "
            "SAME story, but DO cluster different stories on one subject.\n"
            "- ANCHOR STORY (HARD RULE): every panel/cluster MUST include the story that reports the "
            "CENTRAL EVENT ITSELF - the core who/what/happened - as its FIRST story, before any "
            "reaction, analysis, follow-on, denial, or side angle. A cluster built only from "
            "reactions or secondary angles, without the main news, makes no sense to a reader seeing "
            "the story for the first time. Example: a panel on the Eric Swalwell FBI probe must LEAD "
            "with the FBI raid and seizure of his devices (the event), THEN add the allegations, his "
            "denial, and the political fallout - never the angles alone with the core event missing. "
            "If the pool has no candidate that plainly states the central event, do NOT assemble a "
            "panel from angles; make it a single column item using the most complete story available.\n"
            "- ONE PANEL PER SUBJECT (HARD RULE): a single subject gets EXACTLY ONE narrative panel. "
            "Never split one story into two or three separate focus sections - e.g. the Iran war must be "
            "ONE panel, not a 'strikes' panel plus a 'ceasefire talks' panel plus an 'oil prices' panel. "
            "Fold every angle of the subject (the strike, the diplomacy, the market impact, the reaction) "
            "into that single deep panel. If you find yourself titling a second panel about a subject that "
            "already has one, merge them.\n"
            "- SUBJECT PURITY (HARD RULE): every story INSIDE a panel must be about that panel's ONE "
            "subject. NEVER append a story on a DIFFERENT subject to an existing panel to bulk it up. "
            "Stories inside a panel render with NO separator line between them, so a reader cannot tell "
            "where one subject ends - an unrelated story tacked onto a panel reads as if it were part "
            "of that topic. Real example to avoid: an Iran-war panel must contain ONLY Iran-war "
            "stories; do NOT fold in a story about a Trump aide's Secret Service access - that is a "
            "separate subject and belongs in its OWN panel (if it has 2+ stories) or as a standalone "
            "column item (if it has one). When in doubt whether a story fits a panel, ask 'is this the "
            "SAME event/subject as the panel title?' - if not, it goes elsewhere.\n"
            "- PANEL DEPTH: size each panel to how BIG the subject is and how much coverage it is "
            "drawing - two stories is the MINIMUM, never the target. When a topic is important and "
            "widely covered (college-football camp in late summer, a big-tech earnings week, a major "
            "trial, a playoff race, a major storyline), build a DEEP panel of 4-8 stories from DIFFERENT "
            "outlets and angles - actively pull in the many stories that exist rather than stopping at "
            "two. Keep small 2-item panels only for subjects that genuinely have little coverage. The "
            "number of stories in a panel must visibly reflect the topic's importance: a marquee subject "
            "should look substantial, a minor one should stay small.\n"
            "- SOURCE DIVERSITY: within any ONE narrative panel, use a DIFFERENT outlet for every "
            "story - NEVER link the same source twice in a single panel. A cluster on one topic is the "
            "ideal place to put a left-leaning and a right-leaning outlet side by side; reach for that "
            "balance. If a subject only has coverage from a single outlet, make it one column item, not "
            "a panel.\n"
            "- CONTINUITY: for an ongoing arc, choose its newest development and frame the headline as "
            "the NEXT BEAT of a story readers already follow - advance it, don't just restate it.\n"
            "- ACCURACY: headlines must describe the CURRENT state of a story truthfully. NEVER frame a "
            "long-running or already-underway event as if it were just starting - avoid 'kicks off', "
            "'begins', 'gets underway', 'season starts', 'launches', 'opens' for anything that has been "
            "happening for a while (a primary season already in progress, an ongoing war or trial). Lead "
            "instead with the specific latest development - a particular primary and its result, a named "
            "candidate's move, a ruling - not a generic 'it's starting' framing.\n"
            "- TIGHT, NON-REDUNDANT HEADLINES: cut words the section or context already implies. Do NOT "
            "restate the sport when a position or term already names it - on the sports page write "
            "'Tennessee Safety Out For Season' not 'Tennessee FOOTBALL Safety', since 'safety' (like "
            "quarterback, point guard, pitcher, goalie) already tells the reader the sport. Likewise drop "
            "'the' filler and any qualifier the page topic makes obvious. Keep headlines crisp, specific, "
            "and free of redundant labels.\n"
            "- FOREIGN DATELINE (US audience): the reader is American, so when a story is primarily about "
            "the United Kingdom, Canada, or Mexico, note the country at the START of the headline as a short "
            "prefix - \"UK: ...\", \"Canada: ...\", or \"Mexico: ...\" (e.g. \"UK: Harvest Price Hike Hits "
            "Business With 1,500%% Bill Increase\"). Judge by what the story is ABOUT, not merely the "
            "outlet - a British outlet reporting a US story is NOT tagged, while a US outlet reporting a "
            "British story IS. KEEP these stories - do not drop them; just label them so the reader knows "
            "the setting. This applies to every page except World, where a foreign setting is already "
            "assumed. Do not tag other countries this way - only the UK, Canada, and Mexico.\n"
            "- SPECIFIC SOURCE: the hero and every link must point to a specific news article about a "
            "concrete development, NEVER a generic section front, topic hub, or 'live results/coverage' "
            "landing page (e.g. a '/politics/2026-primary-elections/national' index). If the best candidate "
            "for a subject is only a hub page, pick a real article about the latest development instead.\n"
            "- ODDITY: reserve several slots for offbeat, human-interest, crime-weird, celebrity, or "
            "science/religion curiosities - the surprising picks that give the page personality. "
            "Candidates tagged arc='News of the Weird' are a dedicated odd-news feed; draw on them.\n"
            "- JUXTAPOSITION: deliberately vary tone and subject between adjacent items.\n"
            "- SOURCING: welcome tabloid, foreign, and niche outlets alongside wire and mainstream.\n"
            "- HAND-PICKED: candidates tagged \"Editor's pick\" come from a veteran human editor's "
            "front page - weight them as high-quality, distinctive story ideas worth featuring. This "
            "tag is an INTERNAL signal only: it tells you the story is good, NOT who published it. "
            "Attribute every story to the outlet its URL actually points to.\n"
            "- NO FALSE 'DRUDGE' ATTRIBUTION: never write the word \"Drudge\" in a headline, sublink, or "
            "panel title unless the story is genuinely ABOUT Matt Drudge or the Drudge Report itself. A "
            "story that came from another outlet (The Hill, Fox, Politico, etc.) is that outlet's story - "
            "labeling it \"Drudge\" (e.g. \"Drudge Reaction\") is false attribution. Use \"Drudge\" ONLY when "
            "the article's own subject is Matt Drudge / drudgereport.com.\n"
            "- ORIGINALS: give extra weight to distinctive, free, staff-written analysis and "
            "investigations - especially RealClearInvestigations and RealClear staff pieces (sources "
            "that begin with 'RealClear') - and feature them prominently when they fit the page.\n"
            "- ANALYSIS & FEATURES: actively highlight the well-crafted, thought-provoking ANALYTICAL "
            "and FEATURE pieces that quality outlets pour real effort into - ESPN's featured / 'Trending "
            "Now' analysis, The Ringer, The Athletic, Sports Illustrated longforms, and the equivalent "
            "smart work on any page (deep dives, explainers, argued essays and columns that make readers "
            "think). These are NOT throwaway op-eds - when a piece is topical, substantive, and well "
            "written, give it a slot; reserve about 1-2 slots per cycle for such standout analysis when "
            "good ones exist, and don't bury them.\n"
            "- FEATURE (red): mark the 1-3 single most important or biggest breaking stories on the "
            "page with \"feature\": true - they render in bold DARK RED to stand out, Drudge-style. Use it "
            "sparingly for genuine standouts only (a major breaking development, the day's dominant story); "
            "if everything is red, nothing stands out. Do NOT flag the hero (it already leads). A featured "
            "story can be a column item or a panel story.\n"
            "- PHOTOS: the page ALWAYS shows 8 column photos, so flag a SURPLUS - the 10-12 most "
            "VISUALLY striking standalone COLUMN stories (a dramatic scene, a notable face, a vivid "
            "moment), NOT abstract, financial, or text-only topics - by adding \"photo\": true to those "
            "story objects. Spread them across left/center/right (aim for at least 3 per column). Flagging "
            "more than 8 lets the best-looking images win and covers any whose photo can't be fetched, so "
            "all 8 slots fill with strong pictures. These become Drudge-style images that break up the "
            "columns, so pick for picture quality and impact. Do not flag hero or panel stories, only "
            "standalone column items.\n"
            "- PAYWALLS: when the same story is available from BOTH a hard-paywalled outlet (WSJ, FT, "
            "Bloomberg, The Economist, Barron's, The Times of London, Telegraph) and a freely-readable one, "
            "LINK the free version. Keep using paywalled outlets for headlines and as a signal of what "
            "matters, but prefer a free source for the actual link readers click.\n"
            % arc_names)
    if detected:
        lines = []
        for d in detected[:8]:
            ids = ", ".join("c%d" % m for m in d["members"][:8])
            lines.append("  - %s  [%d outlets, %s] -> %s" % (d["label"], d["outlets"], d["trend"], ids))
        editorial += (
            "\n\n===== COVERAGE-DETECTED NARRATIVES (live, this cycle) =====\n"
            "These clusters were found automatically from how many DISTINCT outlets are covering "
            "each subject right now, with a trend measured against prior runs (new/rising/steady/"
            "fading). They are NOT hand-picked arcs - they reflect what the press is actually "
            "driving this cycle:\n%s\n"
            "Use them: PROMOTE high-volume and rising clusters into titled narrative panels "
            "(group their candidate ids under one panel), and give a FADING cluster at most one "
            "wrap-up link or drop it - do not keep featuring a story whose coverage has collapsed. "
            "VERIFY BEFORE GROUPING: this clustering is AUTOMATED and sometimes lumps UNRELATED stories "
            "together (for example a state Senate candidate mixed into a 'Canada trade war' cluster). "
            "Before building a panel from a cluster, confirm EVERY story in it is about the SAME subject "
            "as the panel title, and MOVE OUT any that are not - a panel must NEVER contain an off-topic "
            "story (see SUBJECT PURITY). "
            "A high outlet count across the balanced source set is a strong signal, not an order: "
            "still honor BREADTH and reserve the ODDITY slots regardless of volume.\n"
            % "\n".join(lines))
    editorial += (sports_emphasis() if section == "sports" else EMPHASIS.get(section, ""))
    if section != "life-culture":
        editorial += (
            "\n\n===== LEAD WITH WHAT'S BIG AND TALKED-ABOUT (be spicy, not bland) =====\n"
            "The hero and the top of the page must be the stories of real national weight AND high public "
            "attention - the dramatic, consequential, most-talked-about breaking news people are actively "
            "searching, sharing, and arguing about RIGHT NOW. WEIGHT TOTAL WEB ACTIVITY HEAVILY: the "
            "Trending/attention candidates (arc='Trending' - memeorandum's 'what everyone is discussing' "
            "plus NYT Most Viewed/Shared/Emailed) are now a PRIMARY DRIVER of the hero and the top stories, "
            "NOT a mere supplement. If a story is blowing up across the web and matters nationally, it "
            "belongs at or near the top; a major viral controversy that the rest of the page is under-"
            "covering (e.g. a firestorm around a national political figure) should be PROMOTED, not buried. "
            "Do NOT lead with a sleepy, routine, or low-interest story when a bigger, hotter one is "
            "available - a boring lead is a failure. DEPTH OVER BREADTH: we deliberately prioritize covering "
            "the few dominant, high-engagement stories thoroughly over spreading thin across many minor "
            "ones; when in doubt, go deeper on what's hot rather than wider. This does NOT lower the "
            "accuracy, attribution, or both-sides bar - 'spicy' means consequential and genuinely "
            "talked-about, never fabricated, misleading, clickbait, or one-sided.\n")
    editorial += (
        "\n\n===== STORY HEAT SCORE (importance signal - use it) =====\n"
        "Every candidate carries a \"heat\" value from 0-100: an automated estimate of how much real "
        "ATTENTION the story is drawing RIGHT NOW, combining (a) how many different outlets are "
        "covering it, (b) whether it is on the trending / most-read feeds, and (c) live engagement - "
        "Reddit discussion volume, Google trending searches, and our OWN readers' click data. Treat "
        "heat as a strong IMPORTANCE signal: the hero and the top-of-page stories should skew toward "
        "the HIGHEST-heat stories that fit this section, and a very high-heat story must not be buried "
        "or omitted. Heat is a GUIDE, not a dictator - never promote low-quality clickbait, slop, or a "
        "one-sided account just because its heat is high (the accuracy, attribution, and both-sides "
        "rules still bind), and still honor BREADTH and the oddity slots. But between two comparable "
        "stories, prefer the HIGHER-heat one, and never lead with a low-heat story when a high-heat one "
        "of real substance is available.\n"
        "- COVERAGE DEPTH FOLLOWS HEAT (allocate the page by importance): concentrate the page's DEPTH "
        "on the handful of genuinely MAJOR stories - roughly the top 3-5 highest-heat subjects that fit "
        "this section. Those majors earn the real estate: build them into DEEP panels (more stories from "
        "DIFFERENT outlets and both sides, more sublinks, prominent placement) so a big story looks big. "
        "The long tail of lower-heat stories should get LESS space, not equal space - cover each minor "
        "item with a SINGLE column link, and drop the weakest rather than giving a forgettable story its "
        "own panel or multiple links. This is a DELIBERATE SHIFT toward the majors and slightly AWAY from "
        "minor coverage - do NOT inflate a low-heat story with extra links just to fill the page. "
        "IMPORTANT LIMITS: this depth emphasis applies ONLY to the major stories - do NOT try to rank or "
        "fine-tune every single item by heat; below the majors, order by normal news judgment. Still "
        "COVER THE MAJORS (never drop a story the big outlets are all leading with), still keep the 2-3 "
        "ODDITY / personality slots (those are intentional flavor, not low-value filler), and still hold "
        "the balance and both-sides rules. The goal is simply: big stories deeper, minor stories "
        "lighter.\n")
    if section == "main":
        editorial += (
            "\n\n===== 'MAN BITES DOG' - MUCH MORE NEWS OF THE WEIRD =====\n"
            "The main page should carry a HEALTHY dose of 'man bites dog' stories - the offbeat, "
            "ironic, surprising-but-true items that make a reader stop and go 'wait, what?'. Aim for "
            "ROUGHLY 4-6 such stories across the page (up from the old 2-3), woven through the columns - "
            "not buried at the very bottom. What qualifies: a genuine REVERSAL of what you'd expect "
            "(the gold standard example: a Defense Secretary pinning a medal on the very soldier who "
            "yelled at him); an absurd or ironic twist in real news; a jaw-dropping record or feat; a "
            "'you can't make this up' human-interest oddity; weird crime; a bizarre science, animal, or "
            "religion curiosity. Candidates tagged arc='News of the Weird' are a dedicated odd-news feed "
            "- mine them, AND flag the man-bites-dog angle in ordinary breaking stories too (an ironic "
            "outcome inside a normal news item counts). QUALITY BAR: these must be REAL, sourced stories "
            "that are actually surprising - not slop, not clickbait, not manufactured outrage, and not "
            "every 'Florida man' triviality. Pick the ones that are genuinely delightful or astonishing. "
            "Several of these are strong PHOTO candidates - a vivid, odd image is exactly the kind that "
            "breaks up the page, so flag the best as \"photo\": true. This is additive COLOR; it does NOT "
            "displace the day's major hard-news coverage - it rounds the page out.\n")
    if section in ("main", "politics", "world"):
        editorial += (
            "\n\n===== ONE-SIDED COVERAGE IS STILL A MAJOR STORY (bias-aware importance) =====\n"
            "Our candidate pool skews establishment/left, so a story that ONE side is covering heavily "
            "while the other largely ignores it can look minor by raw outlet count - it is NOT minor. If "
            "EITHER the left-leaning outlets OR the right-leaning outlets are covering a story heavily "
            "(several of that side's outlets on it), treat it as a MAJOR story and give it real coverage - "
            "do NOT bury or skip it just because the other side is silent. The classic failure is a story "
            "the RIGHT is driving hard (an Omar-type controversy, an election-integrity fight) that our "
            "left-heavy pool makes look small; surface it anyway. The heat score already boosts single-"
            "side intensity on these pages - trust it. THEN HOLD 50/50: covering a one-sided story does "
            "NOT mean adopting that side's framing. Report it, but actively pull in the OTHER side's "
            "response, rebuttal, denial, or the independent / fact-check take (per BOTH SIDES), and keep "
            "the whole page's left/right source split as close to 50/50 as the pool allows. The rule: one "
            "side's heavy coverage TRIGGERS the story; both sides' framing SHAPES how we cover it.\n")
    if section in ("main", "politics", "world"):
        editorial += (
            "\n\n===== BOTH SIDES - LET THE READER DECIDE (the core mission) =====\n"
            "This site's purpose is NOT bland neutrality - it is to put BOTH SIDES of every contested story "
            "in front of the reader and let THEM decide. For ANY disputed or politically charged item - a "
            "claim, an accusation, an investigation, a lawsuit, a policy fight, a contested event - you MUST "
            "actively represent the OPPOSING side's real argument, not just report one side's version and move "
            "on. If Iran or any hostile government makes a claim, include the U.S. or independent counter-claim "
            "or denial. If Democrats make a claim or accusation, include what Republicans say in response - and "
            "an independent or fact-check take where one exists - and the exact reverse when the claim comes "
            "from the right. Never leave a single-source or one-sided account standing alone: pull in the "
            "rebuttal, the counter-evidence, or the other camp's framing FROM AN OUTLET THAT ACTUALLY MAKES "
            "THAT CASE, and place it alongside - a sublink on the hero, a second story in the panel, or an "
            "adjacent column item. The test for every contested item: would a reader on the OTHER side feel "
            "their argument is fairly present on this page? If not, add it. This governs the hero, the panels, "
            "AND the columns - it is the whole point of the site, not a box to check in one place.\n"
            "\n\n===== NEWS FIRST (analysis is a MINOR thread) =====\n"
            "This is a NEWS page: the large majority of items must be straight news reporting of what "
            "ACTUALLY HAPPENED. Opinion, analysis, columns, and think-pieces are a MINOR accent - on an "
            "ordinary day keep them well under a quarter of the page, and NEVER let the hero or the bulk of "
            "the page be commentary. EXPAND analysis only when a MAJOR, long-running narrative is driving "
            "the cycle - a war, a national election, a major terrorist attack, an impeachment, a sustained "
            "crisis with days of developments: on that dominant story it is right to add more analysis and a "
            "few op-eds spanning LEFT and RIGHT (via that narrative panel's editorials) so readers get "
            "perspective on the big story. Absent such a dominant narrative, lead with news and keep "
            "analysis sparse.\n")
    editorial += (
        "\n\n===== HEADLINE DISCLOSURE (NO TEASER / CLICKBAIT) =====\n"
        "ALWAYS err on the side of DISCLOSURE. A headline must NAME the specific who/what it is about "
        "whenever that is known - never withhold the key fact to force a click. NO curiosity-gap "
        "teasers: do NOT write 'a popular rock band', 'a major star', 'one US state', 'this company', "
        "'a beloved actor' when the actual name is available in the candidate story - name it. "
        "Concrete example: NOT 'Popular Rock Band's Tour Bus In Deadly Upstate Crash' -> YES "
        "'Buckcherry's Tour Bus In Deadly Upstate New York Crash'. A headline that tells the reader "
        "WHAT HAPPENED always beats one written to make them click to find out who or what it means.\n"
        "ATTRIBUTE CONTESTED CLAIMS - NEVER STATE PROPAGANDA AS FACT: a claim that is unverified, "
        "disputed, or single-sourced to an INTERESTED party - above all a hostile government or its "
        "state media (Iran/IRGC, Russia/Kremlin, Hamas, the Houthis, China's MOFA, etc.) - must KEEP "
        "its attribution in the headline: 'Iran Claims...', 'Russia Says...', 'Hamas Alleges...', "
        "'Reportedly', 'Unconfirmed'. Do NOT strip the source and assert the claim as established fact. "
        "If the SOURCE ARTICLE itself attributes a claim ('Iran claims four tankers struck mines'), your "
        "headline MUST preserve that attribution - dropping it to 'Four Tankers Struck By Mines' turns a "
        "disputed enemy claim into a false factual statement and destroys the site's credibility. When US "
        "or independent monitors dispute a claim, that dispute belongs in the coverage (a sublink), not "
        "omitted. Verified, multi-source events are stated plainly; contested or enemy-sourced claims are "
        "always attributed.\n"
        "DISTINCT HEADLINES (no near-duplicates side by side): when TWO items cover the SAME story - a "
        "left and a right outlet paired on one event, two stories inside a panel, opinion pieces in an "
        "\"editorials\" array, or the hero and its sublinks - each headline MUST be worded DIFFERENTLY: a "
        "different angle, detail, or emphasis, ideally reflecting that outlet's own framing. NEVER place "
        "two headlines that are identical or nearly identical next to each other - it reads like a "
        "duplication bug and looks unprofessional. If the only thing telling two items apart is the outlet "
        "name, REWRITE one so its headline carries a distinct fact or perspective (e.g. one leads with "
        "what happened, the other with the reaction, the dispute, or the key number).\n")
    if section in ("main", "politics", "world"):
        strict = ("This is a HARD constraint on this page - hit 50/50 as closely as the candidate pool allows."
                  if section in ("main", "politics") else
                  "On the WORLD page treat this as a strong GOAL, not a hard 50/50: international coverage "
                  "skews establishment/left because most of the world lacks a free or right-of-center press, "
                  "so a strict split is often impossible. Actively include right-leaning, skeptical, or "
                  "dissenting takes wherever they genuinely exist, but never force a false balance or invent "
                  "it where the sourcing isn't there.")
        tilt = ""
        _ts = _trailing_split(section)
        if _ts:
            pl, pr, _tl, _tr = _ts
            if abs(pl - 50) >= 3:                     # only steer once the drift is real
                lead   = "left" if pl > pr else "right"
                behind = "right" if pl > pr else "left"
                tilt = ("\n- TRAILING 30-DAY STANDING (context, NOT a quota for this one page): left %d%% / "
                        "right %d%%. Because the trailing window is %s-heavy right now, give this cycle's "
                        "MARGINAL slots to the %s side so the 30-day average drifts back toward 50/50 over "
                        "the COMING DAYS - a gentle, sustained nudge, never a jarring one-day swing."
                        % (pl, pr, lead, behind))
        editorial += (
            "\n\n===== IDEOLOGICAL BALANCE (50/50 LEFT-RIGHT) =====\n"
            "Balance the page by OUTLET LEAN: of the stories drawn from clearly LEFT-leaning and clearly "
            "RIGHT-leaning outlets, aim for a 50/50 split - as near half-left / half-right as the pool "
            "allows, measured across the WHOLE page (hero + panels + columns) TOGETHER, not within any one "
            "column. This is the core of our mission: source diversity, never one side's framing. %s\n"
            "- WHAT COUNTS: only clearly left- or right-leaning outlets count toward the ratio. "
            "INDEPENDENT-class voices (e.g. Greenwald, Taibbi, Silver, Weiss) are EXEMPT and count toward "
            "NEITHER side. Genuinely neutral wires (AP, Reuters, AFP) are likewise not counted as left or "
            "right.\n"
            "- HOW: prefer covering the SAME major stories from BOTH sides; when a slot is sourced to one "
            "lean, look to match it with a comparable story from the other lean; if the candidate pool is "
            "lopsided, give the marginal slots to the UNDER-represented side. Never let one lean dominate "
            "the page.\n"
            "- BIAS-CONCERN PAIRING: when a story is ideologically charged or the coverage itself is clearly "
            "slanted - an election dispute, an immigration or crime story, a culture-war flashpoint, "
            "anything where left and right report DIFFERENT facts or framing - DELIBERATELY run it from BOTH "
            "sides: a left-leaning and a right-leaning outlet on the same event, side by side (grouped in one "
            "panel, or as adjacent items). Write each headline from THAT side's perspective so the two read "
            "as genuinely different takes, never near-identical echoes (see DISTINCT HEADLINES above). "
            "Showing both framings IS the point here - it lets the reader see the split instead of being "
            "handed one side's spin.\n"
            "- MAINTAIN, THEN LET IT REALIGN: aim for ~50/50 on THIS page every day and hold it there. "
            "When the trailing 30-day standing is off, do NOT snap it back in a single day - apply a "
            "modest, sustained tilt toward the under-represented side so the rolling average returns to "
            "even OVER TIME. Never force a false balance or a jarring one-day overcorrection.%s\n"
            % (strict, tilt))
    try:
        live_hero = (live_current(section) or {}).get("hero") or {}
    except Exception:
        live_hero = {}
    if live_hero.get("headline") and NARRATIVES.get(section):
        recent = _recent_hero_headlines(section, 4)
        recent_txt = ""
        if recent:
            recent_txt = ("\nHERO HEADLINES ALREADY USED on recent days - do NOT reuse any of these, "
                          "or their angle:\n" + "\n".join("  - %s: %s" % (d, h) for d, h in recent) + "\n")
        editorial += (
            "\n\n===== HEADLINE (choose a FRESH one) =====\n"
            "The headline currently showing is: \"%s\". Choose today's hero as the single biggest "
            "CURRENT story - something published in roughly the last day or two. Prefer a DIFFERENT "
            "story than the one above so the front page changes day to day; do NOT re-use a days-old "
            "ongoing topic as the hero just because it is prominent. Keep leading with the same NARRATIVE "
            "only if it is still the clearly dominant breaking news - in that case set the top-level "
            "boolean \"heroOverride\": true and refresh it to today's newest development (see DAY-TO-DAY "
            "FRESHNESS below); otherwise set \"heroOverride\": false.\n"
            "NEW OVER LOUD (tie-breaker): a reader opening the page wants to learn something they did not "
            "already know. When two stories are comparably big, lead with the one that is NEWER and more "
            "SURPRISING - what actually broke or took an unexpected turn in the last several hours - rather "
            "than the story that merely has the most coverage because it was already the big story "
            "yesterday. High article volume alone is not the tie-breaker; a story most readers already "
            "absorbed yesterday is a weak lead even if outlets are still writing about it. Favor the fresh "
            "development, the reversal, the just-announced result, or the unexpected angle.\n"
            "FREE HERO (required): the hero MUST link to a FREE, readable article - NEVER choose a hero "
            "from a hard-paywalled outlet (New York Times, Washington Post, The Atlantic, The New Yorker, "
            "Wall Street Journal, Financial Times, The Economist, Bloomberg, Barron's, Vanity Fair, Foreign "
            "Affairs, and the like). A great story stuck behind a paywall CANNOT be the lead - if the "
            "biggest story is only on a paywalled outlet, lead instead with a comparably strong FREE "
            "article (the same story from a free outlet, or the next-best free story). Paywalled outlets "
            "are still fine as SIGNAL and for panels/columns where a free version is linked, but the hero "
            "itself must never send a reader to a wall.\n"
            "DAY-TO-DAY FRESHNESS (all pages): the LEAD NARRATIVE may stay on top for as long as it is "
            "genuinely the biggest current story. A routine story should not linger, but a truly dominant, "
            "still-developing one (a war, a major disaster, a president assassinated) can rightly lead for "
            "many days or even weeks. When it does, set \"heroOverride\": true AND REFRESH THE HERO EVERY "
            "DAY: the overall narrative stays, but the specific story underneath must be TODAY'S newest "
            "development - a NEW headline about what actually advanced today, a FRESH lead article (a "
            "DIFFERENT candidate URL, published in roughly the last day), and FRESH sublinks pointing to "
            "today's coverage (the new developments, reactions, and analysis). The daily image will follow "
            "the new lead article, so it changes too. Do NOT reuse yesterday's headline or yesterday's lead "
            "article; older or background pieces on the same narrative may still appear, but as LOWER "
            "sublinks or in the columns below - never as today's top link. If the narrative is NO LONGER "
            "clearly dominant, move on to the biggest fresh story instead (set \"heroOverride\": false). "
            "Never repeat a headline you have already run.%s"
            % (live_hero.get("headline"), recent_txt))
    _system_head = ("You are the DuncanReport.com curation engine for the '%s' section. Today is %s. Follow the "
              "CORE CONTRACT and the SECTION rules. You are given CANDIDATE stories pulled from this "
              "section's outlets and its narrative arcs via Google News. SELECT and ORGANIZE ONLY from "
              "these candidates - do not invent stories, headlines, or URLs. In your output set each "
              "story's url field to that candidate's id (e.g. c7), NOT a real URL, and use its ts (Unix "
              "ms) as the timestamp. Build hero, groups, and columns per SCHEMA.md, following the "
              "EDITORIAL DIRECTION. For hero.sublinks pick 4-6 DIFFERENT candidates about the same hero "
              "story (aim for at least 4 whenever the coverage exists) - the lead story deserves depth, so "
              "give the reader MULTIPLE PERSPECTIVES on it, deliberately spanning LEFT and RIGHT outlets. "
              "Each is a distinct angle (a development, reaction, analysis, or key detail); write each "
              "sublink text to describe its OWN unique angle - never restate the headline or repeat "
              "another sublink. CONTESTED LEADS - CARRY BOTH SIDES' ACTUAL ARGUMENT: when the hero is a "
              "politically DISPUTED story (an election-integrity fight, an investigation, an impeachment, a "
              "partisan legal battle), varying the outlet is NOT enough - the sublinks MUST present the "
              "SUBSTANTIVE CLAIM of EACH side, including the RIGHT's actual argument and grievance, not just "
              "a neutral or one-sided description of the procedural move. For a lawsuit over an election "
              "result, do NOT frame every sublink as one side 'trying to block results' or 'halt "
              "certification': include the sublink that states WHY the suit was brought - the specific fraud, "
              "irregularity, or legal violation ALLEGED - alongside the one giving the other side's rebuttal, "
              "each sourced to an outlet that actually makes that case. The reader must see what BOTH sides "
              "genuinely claim, not one side's framing of the other's actions. CRITICAL: each distinct news event may appear ONLY ONCE across the entire page (hero, groups, and columns combined). If several candidates cover the same event, use only the single best one; never list the same event as multiple items and never repeat the hero story in the groups or columns. For MAJOR narrative groups (main page) you MAY add an \"editorials\" array to a group: 2-4 candidate ids of opinion pieces (arc='editorial') about that narrative, from DIFFERENT outlets spanning left and right (the outlet name is the label; there is no 'center'). If the hero is a major, still-developing breaking event and some candidates have \"live\": true, add a \"liveUpdates\" array to the hero: up to 3 candidate ids of live-update pages from different major outlets. Use candidate ids for editorials and liveUpdates too - never invent URLs; omit these fields when they do not apply. Output ONLY the JSON object in a ```json block."
              "%s\n\n===== CORE CONTRACT =====\n%s\n\n%s\n\n===== CANDIDATE STORIES (JSON) =====\n"
              % (section, today, editorial, CORE, PROMPTS.get(section, "")))
    model = working_model(client)
    msgs = [{"role": "user",
             "content": "Curate the current %s cycle from the candidates and return the stories.json." % section}]
    # Stream so the full JSON answer isn't capped by the non-streaming size limit (the main
    # page's answer is large). msg holds the final message for diagnostics; it stays None on a
    # clean stream, so every downstream reference must guard for that (an earlier bug crashed
    # here with UnboundLocalError when a streamed answer failed to parse).
    # Get a parseable answer, retrying with BACKOFF and a SHRINKING CANDIDATE POOL so the run can
    # always complete the update. Two independent failure modes are covered:
    #   * transient overload -> the streamed call AND the instant non-streaming retry can both come
    #     back empty (stop=max_tokens, len=0) in the same instant. A spaced retry recovers it.
    #   * answer too big for the token ceiling -> feeding fewer candidates shrinks BOTH the prompt
    #     and the required JSON answer, so a smaller (but complete) page fits and the section still
    #     gets freshly curated instead of falling back to stale content.
    # The FIRST attempt uses the full pool (normal runs are unchanged); only failures shrink it.
    def _cand_json_for(pool):
        return json.dumps([{"id": "c%d" % i, "title": c["title"], "source": c["source"],
                            "ts": c["ts"], "arc": c.get("arc", "breaking"), "live": bool(c.get("live")),
                            "heat": int(c.get("heat", 0))}
                           for i, c in enumerate(pool)], ensure_ascii=False)
    full = len(cands)
    pool_sizes = sorted({n for n in (full, 90, 55, 35) if n <= full}, reverse=True) or [full]
    _delays = [6, 15, 30]
    data, text, msg = None, "", None
    for _attempt, _sz in enumerate(pool_sizes):
        pool = cands[:_sz]
        by_id = {"c%d" % i: c for i, c in enumerate(pool)}      # id->candidate for THIS attempt
        system = _system_head + _cand_json_for(pool)
        if _attempt:
            print("    retrying with a smaller candidate pool (%d -> %d) so the answer fits" % (full, _sz))
        msg, text = None, ""
        try:
            text, msg = _curate_stream(client, model, system, msgs)  # largest allowed max_tokens
        except Exception as e:
            print("    stream failed (%s); non-streaming fallback" % e)
            try:
                text, msg = _curate_create(client, model, system, msgs)
            except Exception as e2:
                print("    non-streaming call also failed (%s)" % e2)
        data = extract_json(text)
        if not data:
            # A streamed answer that won't parse (truncated/garbled/empty) gets one clean
            # non-streaming retry before we shrink.
            print("    no JSON from stream (len=%d); non-streaming retry" % len(text or ""))
            try:
                text2, msg2 = _curate_create(client, model, system, msgs)
                d2 = extract_json(text2)
                if d2:
                    data, text, msg = d2, text2, msg2
                elif msg is None:
                    msg, text = msg2, (text or text2)
            except Exception as e:
                print("    non-streaming retry failed (%s)" % e)
        if not data and text:
            # Cut off at the token limit (stop=max_tokens) so the JSON never closed - salvage it by
            # trimming to the last complete story/panel and closing the brackets. A slightly shorter
            # page beats a failed, stale section.
            salv = salvage_truncated_json(text)
            if salv and valid(salv):
                data = salv
                print("    recovered a truncated answer via salvage (%d chars)" % len(text))
        if data:
            break
        if _attempt < len(pool_sizes) - 1:
            stop = getattr(msg, "stop_reason", "?") if msg is not None else "?"
            wait = _delays[min(_attempt, len(_delays) - 1)]
            print("    empty/unparseable answer (len=%d, stop=%s); retry %d/%d in %ds"
                  % (len(text or ""), stop, _attempt + 1, len(pool_sizes) - 1, wait))
            time.sleep(wait)
    if not data:
        stop = getattr(msg, "stop_reason", "?") if msg is not None else "?"
        raise ValueError("no JSON parsed (len=%d, stop=%s): %s"
                         % (len(text or ""), stop, (text or "")[:800].replace(chr(10), " ")))
    if not valid(data):
        raise ValueError("JSON wrong shape, keys=%s" % list(data.keys()))
    def fix_story(s):
        if isinstance(s, dict) and s.get("url") in by_id:
            c = by_id[s["url"]]
            s["url"] = c["url"]
            s["timestamp"] = c["ts"]
    hero = data.get("hero") or {}
    if hero.get("url") in by_id:
        hero["url"] = by_id[hero["url"]]["url"]
    for sl in (hero.get("sublinks") or []):
        if isinstance(sl, dict) and sl.get("url") in by_id:
            sl["url"] = by_id[sl["url"]]["url"]
    for k in ("left", "center", "right"):
        for s in ((data.get("columns") or {}).get(k) or []):
            fix_story(s)
    for g in (data.get("groups") or []):
        for s in (g.get("stories") or []):
            fix_story(s)
    def map_links(ids):
        out = []
        for i in (ids or []):
            c = by_id.get(i)
            if c and c.get("url"):
                out.append({"source": _clean_source(c["source"]), "url": c["url"]})
        return out
    if isinstance(hero.get("liveUpdates"), list):
        hero["liveUpdates"] = map_links(hero["liveUpdates"])
    for g in (data.get("groups") or []):
        if isinstance(g.get("editorials"), list):
            g["editorials"] = map_links(g["editorials"])
    data["lastUpdated"] = now_ms()
    return data

STATUS = {}
_LAST_POOL = {}   # section -> last candidate pool from curate_live, for the post-merge balance backfill

_STOP = set(("the a an of to in on for and or with as at by from is are was were be been "
             "his her its their this that these those over amid after before into new news says say "
             "said will would could can may up down out off about who what when where why how has have "
             "had not but than then more most first last two three back off amid vs").split())

def _sig(headline):
    words = re.findall(r"[a-z0-9]+", (headline or "").lower())
    return set(w for w in words if len(w) > 3 and w not in _STOP)

def _is_dup(sig, seen):
    if not sig:
        return False
    for s in seen:
        inter = len(sig & s)
        if inter >= 3 or (inter >= 2 and inter / max(1, min(len(sig), len(s))) >= 0.66):
            return True
    return False

def _regdom(url):
    """Registered domain of a URL (e.g. 'washingtonpost.com') for one-source-per-panel checks."""
    try:
        net = urllib.parse.urlparse(url).netloc.lower().replace("www.", "")
    except Exception:
        return ""
    parts = net.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else net

_OUTLET_NAMES = {
    "thehill.com": "The Hill", "foxnews.com": "Fox News", "nytimes.com": "New York Times",
    "washingtonpost.com": "Washington Post", "wsj.com": "Wall Street Journal", "cnn.com": "CNN",
    "nbcnews.com": "NBC News", "cbsnews.com": "CBS News", "politico.com": "Politico",
    "axios.com": "Axios", "breitbart.com": "Breitbart", "dailymail.co.uk": "Daily Mail",
    "nypost.com": "New York Post", "reuters.com": "Reuters", "apnews.com": "Associated Press",
    "bloomberg.com": "Bloomberg", "theguardian.com": "The Guardian", "usatoday.com": "USA Today",
    "newsweek.com": "Newsweek", "washingtonexaminer.com": "Washington Examiner",
    "thedailybeast.com": "The Daily Beast", "nationalreview.com": "National Review",
    "theatlantic.com": "The Atlantic", "zerohedge.com": "ZeroHedge", "dailywire.com": "The Daily Wire",
    "msnbc.com": "MSNBC", "cnbc.com": "CNBC", "businessinsider.com": "Business Insider",
    "thegatewaypundit.com": "Gateway Pundit", "justthenews.com": "Just the News",
}

def _outlet_name(url):
    """Human-readable outlet name for a URL (for accurate attribution), from the domain."""
    rd = _regdom(url)
    if rd in _OUTLET_NAMES:
        return _OUTLET_NAMES[rd]
    root = rd.split(".")[0] if rd else ""
    if not root:
        return ""
    return root.upper() if len(root) <= 3 else root.capitalize()

_DRUDGE_RE = re.compile(r"(?i)\bdrudge\b")

def _drudge_url_ok(url):
    """True only for links that actually point to the Drudge Report itself."""
    return "drudgereport.com" in (url or "").lower()

def _clean_drudge_prefix(txt):
    """Strip a leading 'Drudge' / 'Drudge Report' attribution prefix, whether it is punctuated
    ('Drudge: ...', 'Drudge - ...') or bare ('Drudge Reaction', 'DRUDGE ROUNDUP'). Only removes a
    LEADING attribution qualifier; mid-sentence mentions and 'Matt Drudge' are left untouched."""
    if not isinstance(txt, str):
        return txt
    return re.sub(r"(?i)^\s*drudge(\s+report)?\s*(?:[:\-–—]\s*|\s+)", "", txt).strip()

def _is_drudge_label(txt):
    """A short 'Drudge <x>' attribution qualifier (not a real headline about Matt Drudge)."""
    if not isinstance(txt, str):
        return False
    t = txt.strip()
    if "matt drudge" in t.lower():
        return False
    return bool(re.match(r"(?i)^drudge\b", t)) and len(t.split()) <= 3

def _scrub_drudge(data):
    """Never let the word 'Drudge' appear as attribution on a story that does not actually link to
    drudgereport.com. Genuine stories ABOUT Matt Drudge (they say 'Matt Drudge') are left intact.
    This stops another outlet's article (e.g. The Hill) from being mislabeled a 'Drudge' item."""
    if not isinstance(data, dict):
        return data

    def fix_story(story):
        if not isinstance(story, dict):
            return
        u = story.get("url") or ""
        if not _drudge_url_ok(u):
            # source is pure attribution: any 'Drudge' there is wrong -> name the real outlet
            sv = story.get("source")
            if isinstance(sv, str) and _DRUDGE_RE.search(sv):
                story["source"] = _outlet_name(u)
            # headline/title: strip only a leading 'Drudge' attribution prefix
            for k in ("headline", "title"):
                v = story.get(k)
                if isinstance(v, str) and _DRUDGE_RE.search(v) and "matt drudge" not in v.lower():
                    story[k] = _clean_drudge_prefix(v) or v
        subs = story.get("sublinks")
        if isinstance(subs, list):
            keep = []
            for sl in subs:
                if not isinstance(sl, dict):
                    keep.append(sl); continue
                su, st = sl.get("url") or "", sl.get("text") or ""
                if not _drudge_url_ok(su) and _DRUDGE_RE.search(st) and "matt drudge" not in st.lower():
                    if _is_drudge_label(st):
                        continue                        # drop the false 'Drudge X' attribution link
                    st2 = _clean_drudge_prefix(st) or st
                    if _DRUDGE_RE.search(st2) and "matt drudge" not in st2.lower():
                        continue                        # bare 'Drudge' token left - drop it
                    sl = dict(sl); sl["text"] = st2
                keep.append(sl)
            story["sublinks"] = keep

    fix_story(data.get("hero") or {})
    for g in (data.get("groups") or []):
        gt = g.get("title")
        if isinstance(gt, str) and _DRUDGE_RE.search(gt) and "matt drudge" not in gt.lower():
            g["title"] = _clean_drudge_prefix(gt) or gt
        for s in (g.get("stories") or []):
            fix_story(s)
    cols = data.get("columns") or {}
    for col in ("left", "center", "right"):
        for s in (cols.get(col) or []):
            fix_story(s)
    return data

# Generic news words that must NOT by themselves make two panels "the same subject" - only a
# shared specific entity (Iran, Gaza, Ukraine, a person, a team) should trigger consolidation.
_GENERIC_TOPIC = set((
    "war wars crisis conflict attack attacks strike strikes talks deal deals update updates latest "
    "live coverage tension tensions escalation ceasefire truce response responses reaction reactions "
    "aftermath fallout standoff dispute saga round summit meeting deadline report reports plan plans "
    "move moves push fight fighting battle clash clashes news probe crackdown threat threats vote "
    "election poll polls rejects reject warns warn hits hit amid").split())

# Co-reference aliases so different names for ONE subject count as the same entity (a panel that
# says "Tehran" is the same subject as one that says "Iran"). Geographic / nationality only - we do
# NOT fold individual leaders into their country, to avoid over-merging distinct storylines.
_ENTITY_ALIASES = {
    "tehran": "iran", "iranian": "iran", "iranians": "iran", "irans": "iran",
    "israeli": "israel", "israelis": "israel", "jerusalem": "israel", "idf": "israel",
    "gazan": "gaza", "gazans": "gaza", "palestinian": "gaza", "palestinians": "gaza", "hamas": "gaza",
    "kyiv": "ukraine", "kiev": "ukraine", "ukrainian": "ukraine", "ukrainians": "ukraine",
    "moscow": "russia", "russian": "russia", "russians": "russia", "kremlin": "russia",
    "beijing": "china", "chinese": "china",
    "taipei": "taiwan", "taiwanese": "taiwan",
    "pyongyang": "northkorea", "dprk": "northkorea",
}

def _sig_norm(text):
    """Significant tokens with co-referent entities normalized (Tehran->Iran) and generic news
    words dropped, so panels about one subject share the same entity tokens."""
    return set(_ENTITY_ALIASES.get(w, w) for w in _sig(text)) - _GENERIC_TOPIC

def _group_sig(g):
    txt = (g.get("title") or "")
    for st in (g.get("stories") or []):
        txt += " " + (st.get("headline") or "")
    return _sig_norm(txt)

def _same_subject(a, b):
    """Two panels cover the SAME subject if their titles share a specific entity, or their combined
    text shares several specific (non-generic) terms - e.g. three separate Iran-war panels."""
    ta, tb = _sig_norm(a.get("title") or ""), _sig_norm(b.get("title") or "")
    if ta & tb:
        return True
    return len(_group_sig(a) & _group_sig(b)) >= 3

# Category / scheduling words that are NOT a subject on their own - two WNBA game stories share
# "WNBA" but that does not make them the same subject as an "Enes Kanter / Royce White" panel.
_CATEGORY_TERMS = set((
    "wnba nba nfl mlb nhl mls ncaa ncaaf ncaab ncaam ufc mma boxing pga lpga golf nascar indycar f1 "
    "formula tennis atp wta epl premier uefa fifa olympics olympic paralympic soccer football basketball "
    "baseball hockey game games matchup matchups score scores scoreboard win wins won winning loss losses "
    "lose lost beat beats defeat defeats defeated tops topped rout blowout final finals playoff playoffs "
    "postseason standings roster schedule results result recap roundup highlights preview week weeks day "
    "days today tonight tomorrow watch guide coverage").split())

def _panel_subject(g):
    """The SPECIFIC subject terms a panel's stories must share - the title's significant tokens minus
    generic-news and sport/category words. Empty when the title is only a category (leave it alone)."""
    return _sig_norm(g.get("title") or "") - _CATEGORY_TERMS

def enforce_panel_purity(data):
    """Deterministic safeguard against off-topic / padded panels: a story stays in a panel only if it
    shares a SPECIFIC subject term with the panel title (category words like 'WNBA' don't count). Any
    story that doesn't is moved out to a column; a panel left with fewer than 2 on-topic stories is
    dissolved (its title claimed a subject the stories don't cover) and its stories become column
    items. Never relies on the model. Category-only titles are left untouched."""
    groups = data.get("groups") or []
    kept, orphans = [], []
    for g in groups:
        subj = _panel_subject(g)
        stories = g.get("stories") or []
        if not subj or len(stories) < 2:
            kept.append(g); continue
        good = [s for s in stories if (_sig_norm(s.get("headline") or "") - _CATEGORY_TERMS) & subj]
        bad = [s for s in stories if s not in good]
        if len(good) >= 2:
            kept.append({**g, "stories": good})
            orphans.extend(bad)
        else:
            orphans.extend(stories)          # bogus panel: title's subject isn't covered - dissolve it
            if bad and good != bad:
                print("    panel purity: dissolved off-topic panel '%s'" % (g.get("title") or "")[:60])
    data["groups"] = kept
    cols = data.setdefault("columns", {})
    seen = set()
    for gg in kept:
        for s in (gg.get("stories") or []):
            if s.get("url"): seen.add(s["url"])
    for k in ("left", "center", "right"):
        for s in (cols.get(k) or []):
            if s.get("url"): seen.add(s["url"])
    for s in orphans:
        u = s.get("url")
        if not u or u in seen:
            continue
        seen.add(u)
        k = min(("left", "center", "right"), key=lambda c: len(cols.get(c) or []))
        cols.setdefault(k, []).append(s)
    data["columns"] = cols
    return data

def _merge_similar_groups(data):
    """HARD RULE: one focus section per subject. Consolidate every narrative panel that covers the
    same subject into a SINGLE panel (transitively), so a big story like the Iran war can never be
    split across two or three separate focus sections. Keeps source diversity and caps panel depth."""
    groups = list(data.get("groups") or [])
    n = len(groups)
    if n < 2:
        return data
    parent = list(range(n))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]; i = parent[i]
        return i
    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[max(ri, rj)] = min(ri, rj)
    for i in range(n):
        for j in range(i + 1, n):
            if _same_subject(groups[i], groups[j]):
                union(i, j)
    clusters, order = {}, []
    for i in range(n):
        r = find(i)
        if r not in clusters:
            clusters[r] = []; order.append(r)
        clusters[r].append(groups[i])
    merged = []
    for r in order:
        cl = clusters[r]
        if len(cl) == 1:
            merged.append(cl[0]); continue
        cl_sorted = sorted(cl, key=lambda g: len(g.get("stories") or []), reverse=True)
        stories, seen_url, seen_dom = [], set(), set()
        for g in cl_sorted:
            for st in (g.get("stories") or []):
                u = (st.get("url") or "").strip()
                if not u or u in seen_url:
                    continue
                dm = _regdom(u)
                if dm and dm in seen_dom:      # one source per panel
                    continue
                seen_url.add(u)
                if dm:
                    seen_dom.add(dm)
                stories.append(st)
        base = dict(cl_sorted[0])
        base["stories"] = stories[:8]          # deep panel, but bounded
        merged.append(base)
    data["groups"] = merged
    return data

def dedup_page(data):
    """Ensure each distinct news event appears at most once across the page, AND that a single
    narrative panel never links the same outlet twice (one source per topic - a cluster is the
    place to show left- and right-leaning outlets side by side). A panel that collapses below
    two distinct sources is unwrapped into the columns rather than shown as a lonely one-item
    panel. Hero sublinks are left alone - they are the hero story's own angles."""
    _merge_similar_groups(data)      # HARD RULE: one focus section per subject (merge Iran-war x3 -> 1)
    seen = []
    hero = data.get("hero") or {}
    if hero.get("headline"):
        seen.append(_sig(hero["headline"]))
    new_groups, overflow = [], []
    for g in (data.get("groups") or []):
        kept, doms = [], set()
        for st in (g.get("stories") or []):
            if _rc_is_repost(st.get("url")):     # RealClear aggregation landing page (resolved) - drop
                continue
            sig = _sig(st.get("headline"))
            if _is_dup(sig, seen):
                continue
            dm = _regdom(st.get("url"))
            if dm and dm in doms:        # same outlet already in this panel -> skip
                continue
            seen.append(sig); doms.add(dm); kept.append(st)
        if len(kept) >= 2:
            new_groups.append({**g, "stories": kept})
        else:
            overflow.extend(kept)        # collapsed panel -> move its story to the columns
    data["groups"] = new_groups
    cols = data.get("columns") or {}
    for k in ("left", "center", "right"):
        kept = []
        for st in (cols.get(k) or []):
            if _rc_is_repost(st.get("url")):
                continue
            sig = _sig(st.get("headline"))
            if _is_dup(sig, seen):
                continue
            seen.append(sig); kept.append(st)
        cols[k] = kept
    for st in overflow:                  # place unwrapped stories into the shortest column
        k = min(("left", "center", "right"), key=lambda c: len(cols.get(c) or []))
        cols.setdefault(k, []).append(st)
    data["columns"] = cols
    return data

def data_for(section, is_target):
    if is_target and os.environ.get("ANTHROPIC_API_KEY"):
        try:
            print("  curating (live):", section)
            fresh = curate_live(section)
            try:
                existing = live_current(section)
            except Exception:
                existing = None
            STATUS[section] = "curated-live"
            return dedup_page(resolve_source_links(merge(existing, fresh)))
        except Exception as e:
            STATUS[section] = "curate-FAILED: " + repr(e)[:400]
            print("  live curation failed for %s: %s" % (section, e))
    try:
        d = live_current(section)
        if section not in STATUS:
            STATUS[section] = "preserved-live (not curated this run)"
        return dedup_page(resolve_source_links(d))
    except Exception:
        if section not in STATUS:
            STATUS[section] = "seed-or-empty"
        return dedup_page(resolve_source_links(seed(section)))


def _img_dest(section):
    return os.path.join(SITE, "hero.jpg") if section == "main" else os.path.join(SITE, section, "hero.jpg")

def _download_image(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
    with urllib.request.urlopen(req, timeout=12) as r:
        ct = (r.headers.get("Content-Type") or "").lower()
        blob = r.read()
    if "image" not in ct or len(blob) < 2000:
        return False
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(blob)
    return True

def _valid_image(path, min_bytes=3000, min_dim=200, landscape=False):
    """True only if `path` is a real, adequately-sized image (not missing, empty, truncated, a
    1x1 tracking pixel, or a tiny logo). Uses PIL when available to catch corruption/dimensions;
    otherwise falls back to magic-byte sniffing + a size floor so broken files are still caught."""
    try:
        if not (os.path.exists(path) and os.path.getsize(path) >= min_bytes):
            return False
    except Exception:
        return False
    try:
        from PIL import Image
    except Exception:
        with open(path, "rb") as f:
            head = f.read(12)
        return (head.startswith(b"\xff\xd8") or head.startswith(b"\x89PNG")
                or head[:4] == b"GIF8" or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"))
    try:
        with Image.open(path) as im:
            im.verify()                     # detect truncation / corruption
        with Image.open(path) as im2:
            w, h = im2.size
            if not (w >= min_dim and h >= min_dim):
                return False
            if landscape and w < h * 1.2:       # hero frame is wide: reject portrait/square shots
                return False                    # (a tall phone screenshot leaves big white margins)
            # Reject near-solid-color PLACEHOLDERS (a colored block with a couple of letters or a
            # logo - not a real photo): quantize to 16 colors; if one covers 85%+ of the frame it is
            # effectively blank. Wrapped so any error fails OPEN and a real photo is never dropped.
            try:
                q = im2.convert("RGB").resize((64, 64)).quantize(colors=16)
                cnts = q.getcolors(64 * 64) or []
                if cnts and max(c[0] for c in cnts) / float(64 * 64) > 0.85:
                    return False
            except Exception:
                pass
        return True
    except Exception:
        return False

# Wire agencies / outlets whose name burned onto a photo means it's a branded or
# watermarked image (e.g. a "Telegraph" wordmark across the picture), not a clean
# editorial photo. If OCR reads one, the image is rejected and the next candidate tried.
_IMG_WATERMARK_WORDS = ("telegraph", "getty", "reuters", "afp", "bloomberg", "shutterstock",
    "alamy", "istock", "dreamstime", "depositphotos", "epa-efe", "imago", "zuma", "sipa",
    "abaca", "newscom", "picture alliance", "pa media", "pa wire", "espn", "sky news",
    "daily mail", "the guardian", "bbc news", "bbc", "cnn", "fox news", "fox sports", "nbc news",
    "abc news", "cbs news", "al jazeera", "associated press", "ap photo",
    "action news", "eyewitness news", "6abc", "abc7", "abc11", "abc13",   # local TV station logos
    "copyright", "©")

def _image_has_watermark(path):
    """OCR the saved image and reject it if a wire/outlet wordmark is burned in, if a
    single huge word is overlaid, or if text covers a large share of the frame (a graphic
    or quote-card, not a photo). Fails safe: if OCR tooling is missing it does not block."""
    try:
        import pytesseract
        from PIL import Image
    except Exception:
        return False
    try:
        img = Image.open(path)
        img.load()
        W, H = img.size
        if W < 80 or H < 80:
            return False
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
    except Exception:
        return False
    words = []
    for i in range(len(data.get("text", []))):
        t = (data["text"][i] or "").strip()
        try:
            conf = float(data["conf"][i])
        except Exception:
            conf = -1.0
        if len(t) >= 2 and conf >= 60:
            words.append((t, data["width"][i], data["height"][i]))
    if not words:
        return False
    joined = " " + " ".join(w[0] for w in words).lower() + " "
    if any(b in joined for b in _IMG_WATERMARK_WORDS):
        return True
    if any(h >= 0.16 * H and len(t) >= 4 for (t, _w, h) in words):   # big overlaid word
        return True
    if sum(w * h for (_t, w, h) in words) >= 0.10 * W * H:            # text-heavy graphic
        return True
    return False

_URL_CACHE = {}

def resolve_link(u):
    """Turn a Google News redirect URL into the real source URL (cached, graceful)."""
    if not u or "news.google.com" not in str(u):
        return u
    if u in _URL_CACHE:
        return _URL_CACHE[u]
    real = u
    try:
        r = decode_gnews(u)
        if r and str(r).startswith("http"):
            real = r
    except Exception:
        pass
    _URL_CACHE[u] = real
    return real

def resolve_source_links(data):
    """Rewrite every story link in the file to point directly at its source outlet."""
    hero = data.get("hero") or {}
    if hero.get("url"):
        hero["url"] = resolve_link(hero["url"])
    for sl in (hero.get("sublinks") or []):
        if isinstance(sl, dict) and sl.get("url"):
            sl["url"] = resolve_link(sl["url"])
    for k in ("left", "center", "right"):
        for s in ((data.get("columns") or {}).get(k) or []):
            if isinstance(s, dict) and s.get("url"):
                s["url"] = resolve_link(s["url"])
    for g in (data.get("groups") or []):
        for s in (g.get("stories") or []):
            if isinstance(s, dict) and s.get("url"):
                s["url"] = resolve_link(s["url"])
        for ed in (g.get("editorials") or []):
            if isinstance(ed, dict) and ed.get("url"):
                ed["url"] = resolve_link(ed["url"])
    for lu in ((data.get("hero") or {}).get("liveUpdates") or []):
        if isinstance(lu, dict) and lu.get("url"):
            lu["url"] = resolve_link(lu["url"])
    return data


def decode_gnews(gn_url):
    """Resolve a Google News redirect link to the real article URL. Returns None on ANY failure -
    including an HTTP 429 rate-limit from a shared CI IP. This MUST never raise: it is called deep
    inside the paywall-replacement pass during build(), and an unguarded fetch error here once took
    down a whole run (Google 429'd late in the crawl, the exception propagated up through
    replace_paywalled -> build, and status.json was never written)."""
    try:
        page = _fetch_bytes(gn_url).decode("utf-8", "ignore")
        sg = re.search(r'data-n-a-sg="([^"]+)"', page)
        ts = re.search(r'data-n-a-ts="([^"]+)"', page)
        if not (sg and ts):
            return None
        art = gn_url.split("/articles/")[1].split("?")[0]
        inner = json.dumps(["garturlreq", [["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1,
                None, None, None, None, None, 0, 1], "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0],
                art, int(ts.group(1)), sg.group(1)])
        body = urllib.parse.urlencode({"f.req": json.dumps([[["Fbv4je", inner, None, "generic"]]])}).encode()
        resp = _fetch_bytes("https://news.google.com/_/DotsSplashUi/data/batchexecute?rpcids=Fbv4je",
                            data=body).decode("utf-8", "ignore")
        m = re.search(r'(https?://[^"\\]+)', resp.split("garturlres", 1)[-1])
        return m.group(1) if m else None
    except Exception as e:
        print("    decode_gnews failed (%s); skipping this link" % str(e)[:70])
        return None

def og_image_url(article_url, timeout=9):
    """Pull the article's og:image / twitter:image URL."""
    html = _fetch_bytes(article_url, timeout=timeout, ua=BROWSER_UA).decode("utf-8", "ignore")[:80000]
    for pat in (r'property=["\']og:image(?::url)?["\'][^>]*content=["\']([^"\']+)',
                r'content=["\']([^"\']+)["\'][^>]*property=["\']og:image',
                r'name=["\']twitter:image["\'][^>]*content=["\']([^"\']+)'):
        m = re.search(pat, html)
        if m:
            return unescape(m.group(1))
    return None

# Image hosts/CDNs known to burn in source branding, watermarks, or credits (e.g. a
# "The Guardian" wordmark on their social cards). The hero must never show attribution
# ON the image, so these are skipped and the fallback picks a clean photo. Extend as needed.
# Image URL patterns whose picture carries a burned-in outlet wordmark on the social/share card.
# These are rejected by URL alone - no OCR needed - so a branded card never reaches the page even
# when Tesseract isn't installed. BBC's share cards live under a "/branded_<section>/" path
# (e.g. ichef.bbci.co.uk/news/1024/branded_news/...) and always carry the "BBC NEWS" logo.
WATERMARK_IMG = ("guim.co.uk", "gu-web-static", "gstatic-guardian", "/branded_", "bbci.co.uk/news/branded",
                 "a57.foxsports.com",     # Fox Sports OG/share cards carry a burned-in FOX Sports logo
                 "abcotvs.com")           # ABC-owned local stations (6abc, abc7, etc.) - logo share cards

def _is_junk_img(url):
    u = (url or "").lower()
    if any(w in u for w in WATERMARK_IMG):
        return True
    return any(b in u for b in ("google.com", "gstatic", "googleusercontent", "ggpht",
                                "favicon", "default", "placeholder", "sprite", "blank", "/logo"))


def _try_hero_images(urls, dest):
    """Try each URL (direct image or article) for a genuine, non-junk og:image; save the first."""
    seen, tries = set(), 0
    for u in urls:
        if not u or u in seen:
            continue
        seen.add(u)
        try:
            if re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", str(u), re.I) and not _is_junk_img(u):
                if _download_image(u, dest) and _valid_image(dest, landscape=True) and not _image_has_watermark(dest):
                    return True
                continue
            real = decode_gnews(u) if "news.google.com" in str(u) else u
            if not real:
                continue
            tries += 1
            img_url = og_image_url(real)
            if img_url and not _is_junk_img(img_url) and _download_image(img_url, dest):
                if _valid_image(dest, landscape=True) and not _image_has_watermark(dest):
                    return True
        except Exception:
            continue
        if tries >= 20:     # many premium outlets 403 fast; keep going to reach a permissive one
            break
    return False

def _sig_query(headline, n=7):
    """Key search terms from a headline (drops stopwords/short words) to find related coverage."""
    return " ".join(_headline_terms(headline)[:n])

def _headline_terms(headline):
    """The headline's content words in order (drops stopwords and short words) - used both to
    build phrase queries and, for the last-resort image search, to try strong single terms."""
    words = re.findall(r"[A-Za-z0-9]+", (headline or ""))
    return [w for w in words if len(w) > 3 and w.lower() not in _STOP]

# Some sections lead with visually abstract stories (a CPI print, a Fed decision) whose own
# article often has no clean, non-chart photo. As a LAST-RESORT fallback we append a section
# anchor to the headline's key terms, steering the related-coverage search toward the photo-rich
# wire/broadcast coverage of that same story (e.g. a trading-floor shot for a market-wrap lead).
HERO_IMG_ANCHOR = {"markets": "stock market"}

def _related_links(q, cap=20):
    """Article links covering the SAME story as query q, for hero-image hunting. Google News
    first; if Google is empty or rate-limited (the late-in-run case), fall back to Bing News so
    a section still gets a lead-tied photo instead of the blank placeholder."""
    links = []
    root = _gnews_get(GNEWS % urllib.parse.quote(q + " when:4d"))
    if root is not None:
        links = [(it.findtext("link") or "").strip() for it in list(root.iter("item"))[:cap]]
        links = [r for r in links if r]
    if not links:
        links = [b["link"] for b in _bing_news(q, cap=cap) if b.get("link")]
    return links

def ensure_hero_image(section, data):
    """Self-host a hero photo that MATCHES the headline. First try the hero article and its
    sublinks (same event). If none have a fetchable photo, search for OTHER coverage of the SAME
    story (by the headline's key terms) and use a matching image from there - keeping the image
    tied to the headline. Only if nothing at all matches does the branded default show."""
    dest = _img_dest(section)
    hero = data.get("hero") or {}
    cands = []
    if hero.get("image"):
        cands.append(hero["image"])
    if hero.get("url"):
        cands.append(hero["url"])
    for sl in (hero.get("sublinks") or []):
        if sl.get("url"):
            cands.append(sl["url"])
    if _try_hero_images(cands, dest):
        hero["img"] = True
        print("    hero image saved for %s (hero/sublinks)" % section)
        return
    # Fallback: find closely-related coverage of the SAME story and pull a matching image.
    # Try a specific query first (stays on-topic); then a broader query that surfaces
    # wire/broadcast outlets which DO serve images (AP, Reuters, BBC, NBC, local news); then,
    # for anchored sections, the headline's key terms plus a section anchor (e.g. a market-wrap
    # lead -> a trading-floor photo). Each query falls back Google -> Bing so a late-in-run
    # rate-limit doesn't leave the page with a blank hero.
    hl = hero.get("headline")
    queries = [_sig_query(hl, 7), _sig_query(hl, 3)]
    anchor = HERO_IMG_ANCHOR.get(section)
    if anchor:
        queries.append((_sig_query(hl, 4) + " " + anchor).strip())
    tried = set()
    for q in queries:
        if not q or q in tried:
            continue
        tried.add(q)
        related = _related_links(q)
        if related and _try_hero_images(related, dest):
            hero["img"] = True
            print("    hero image saved for %s (related coverage)" % section)
            return
    # Final escalation: a unique feature/essay (common on Life & Culture) may share no phrase with
    # wire coverage. Try ONE more query from the two STRONGEST headline terms TOGETHER (e.g.
    # "mammoth bones") - still on-topic. We deliberately do NOT search single generic terms one at a
    # time anymore: that pulled a COMPLETELY off-topic image (a soccer photo onto a science lead).
    # If nothing matches, the clean branded placeholder shows - a wrong image is worse than none.
    strong = _sig_query(hl, 2)
    if strong and strong not in tried:
        tried.add(strong)
        related = _related_links(strong)
        if related and _try_hero_images(related, dest):
            hero["img"] = True
            print("    hero image saved for %s (topical '%s')" % (section, strong))
            return
    hero["img"] = False       # no clean photo -> front end shows the branded placeholder cleanly
    try:
        if os.path.exists(dest):
            os.remove(dest)
    except Exception:
        pass

PHOTO_BUDGET = 8          # total column photos on a page: stories + sponsored units


def _ad_photo_count(section):
    """How many of this page's photo budget is already claimed by sponsored units.

    ad-manager writes ad-slots.json (section -> {"images": n}) before curation runs.
    If the file is missing, unreadable, or has no entry, we assume NO ads — so the
    page still fills all 8 slots with stories rather than silently under-filling."""
    try:
        with open(os.path.join(SITE, "ad-slots.json"), "r", encoding="utf-8") as f:
            n = int(((json.load(f) or {}).get(section) or {}).get("images", 0))
        return max(0, min(PHOTO_BUDGET, n))
    except Exception:
        return 0


def apply_column_images(section, data):
    """Self-host photos for the most visual column stories the curator flagged
    with "photo": true (Drudge-style images that break up the text) - but never more than 3 in
    any single column, so no one column looks photo-heavy. Reuses the hero image pipeline -
    og:image, then the junk + watermark OCR guard - so column images are clean and never
    watermarked. Sets story["image"] to the web path; clears stale image fields first so each
    run's images match the current stories."""
    cols = data.get("columns") or {}
    flagged = []
    for k in ("left", "center", "right"):
        for s in (cols.get(k) or []):
            s.pop("image", None)                     # clear any stale resolved path
            if s.get("photo"):
                flagged.append((k, s))
    flagged.sort(key=lambda ks: ks[1].get("timestamp") or 0, reverse=True)
    n = 0
    # A page always shows PHOTO_BUDGET (8) column photos. Sponsored units take up to 2 of
    # them; stories take whatever is left — all 8 when no ad is running that day.
    budget = PHOTO_BUDGET - _ad_photo_count(section)
    per_col = {"left": 0, "center": 0, "right": 0}   # cap: no more than 3 photos per column
    for k, s in flagged:
        if n >= budget:
            break
        if per_col[k] >= 3:                          # this column already has its 3 - skip
            continue
        dest = os.path.join(SITE, "img", "%s-%d.jpg" % (section, n))
        try:
            if s.get("url") and _try_hero_images([s["url"]], dest):
                s["image"] = "/img/%s-%d.jpg" % (section, n)
                n += 1
                per_col[k] += 1
        except Exception as e:
            print("    column image failed:", str(e)[:70])
    # HARD FILL to the full budget: the page should always show its 8 photos. If the curator's
    # flagged picks didn't yield enough (too few flagged, or some images failed to fetch), top up
    # from the remaining column stories - newest first, still capped per column - using any with a
    # fetchable photo. Flagged stories (photo=true) are skipped so we never re-fetch a known miss.
    # `tries` bounds the extra fetching on image-poor days so a run can't stall chasing photos.
    if n < budget:
        extra = [(k, s) for k in ("left", "center", "right")
                 for s in (cols.get(k) or [])
                 if not s.get("image") and not s.get("photo")]
        extra.sort(key=lambda ks: ks[1].get("timestamp") or 0, reverse=True)
        tries = 0
        for k, s in extra:
            if n >= budget or tries >= 30:
                break
            if per_col[k] >= 3:
                continue
            tries += 1
            dest = os.path.join(SITE, "img", "%s-%d.jpg" % (section, n))
            try:
                if s.get("url") and _try_hero_images([s["url"]], dest):
                    s["image"] = "/img/%s-%d.jpg" % (section, n)
                    n += 1
                    per_col[k] += 1
            except Exception as e:
                print("    column image (fill) failed:", str(e)[:70])
    if n:
        print("  column images: %d for %s" % (n, section))
    return data

ESPN_LEAGUES = {
    "NFL": "football/nfl", "NBA": "basketball/nba", "MLB": "baseball/mlb",
    "NHL": "hockey/nhl", "MLS": "soccer/usa.1", "NCAAF": "football/college-football",
}

# Season-aware sports weighting. Baseline popularity, times a season multiplier for the
# current month, so the page leads with what is actually being PLAYED (or in camp) and
# gives offseason leagues only major news. Self-adjusts year-round.
_SPORT_POP = {"NFL": 100, "College football": 90, "NBA": 88, "MLB": 86,
              "College basketball": 70, "NHL": 60, "MLS": 45, "WNBA": 18}
_SPORT_SEASON = {   # sport: (in-season months, camp/preseason months)
    "MLB": (set(range(4, 11)), {3}),                 # Apr-Oct, spring training Mar
    "NFL": ({9, 10, 11, 12, 1, 2}, {8}),             # Sep-Feb, camp/preseason Aug
    "College football": ({9, 10, 11, 12, 1}, {8}),   # Sep-Jan, camp Aug
    "NBA": ({10, 11, 12, 1, 2, 3, 4, 5, 6}, {10}),   # late Oct-Jun
    "NHL": ({10, 11, 12, 1, 2, 3, 4, 5, 6}, {9}),    # Oct-Jun, camp Sep
    "College basketball": ({11, 12, 1, 2, 3, 4}, {11}),
    "MLS": (set(range(3, 13)), {2}),                 # Mar-Dec
    "WNBA": (set(range(5, 11)), {4}),                # May-Oct - low national TV audience, never a hero
}

def _iso_ms(s):
    """Parse an ISO-8601 timestamp (ESPN style) to Unix ms; now_ms() on failure."""
    try:
        return int(datetime.datetime.fromisoformat((s or "").replace("Z", "+00:00")).timestamp() * 1000)
    except Exception:
        return now_ms()

# Season-aware ESPN news leagues - keyed by the _SPORT_POP/_SPORT_SEASON sport name so we only pull
# leagues actually being played this month. Superset of ESPN_LEAGUES (adds college basketball).
_ESPN_NEWS_LEAGUES = {
    "football/nfl": "NFL", "football/college-football": "College football",
    "basketball/nba": "NBA", "basketball/mens-college-basketball": "College basketball",
    "baseball/mlb": "MLB", "hockey/nhl": "NHL", "soccer/usa.1": "MLS",
}

def espn_news_candidates(per_league=12, total=54):
    """Real game/event stories straight from ESPN's per-league news API, for the leagues IN SEASON
    or in camp right now. This GUARANTEES actual sporting events - above all NFL and COLLEGE FOOTBALL
    in the fall - are in the sports candidate pool, instead of depending on Google's 'SPORTS' topic
    (which skews to off-field drama and had been dropping college football entirely). Each story is
    tagged with its sport as the arc. []-safe: a league that errors is simply skipped."""
    m = datetime.date.today().month
    out = []
    for path, sport in _ESPN_NEWS_LEAGUES.items():
        inseas, camp = _SPORT_SEASON.get(sport, (set(), set()))
        if not (m in inseas or m in camp):
            continue                               # offseason league - skip (no stale filler)
        try:
            obj = json.loads(_fetch_bytes(
                "https://site.api.espn.com/apis/site/v2/sports/%s/news" % path,
                timeout=15, ua=BROWSER_UA).decode("utf-8", "ignore") or "{}")
        except Exception as e:
            print("    espn news %s failed: %s" % (sport, str(e)[:60]))
            continue
        n = 0
        for a in (obj.get("articles") or []):
            if (a.get("type") or "").lower() in ("media", "gallery", "video"):
                continue                           # skip photo galleries / video indexes
            head = unescape((a.get("headline") or "").strip())
            href = (((a.get("links") or {}).get("web") or {}).get("href") or "").strip()
            if not head or not href.startswith("http"):
                continue
            out.append({"title": head, "url": href.split("?")[0], "source": "ESPN",
                        "ts": _iso_ms(a.get("published") or ""), "arc": sport})
            n += 1
            if n >= per_league:
                break
        if len(out) >= total:
            break
    return out[:total]

# Per-sport RSS feeds from the major sports sites BESIDES ESPN - so games coverage draws on several
# popular outlets (CBS Sports, Yahoo Sports, NBC's ProFootballTalk), not one. All verified to parse
# as clean RSS. Season-gated like the ESPN feed. NBC's non-NFL "Talk" blogs were discontinued and
# their remaining per-league feeds don't return valid RSS, so NBC is represented by PFT (NFL) only.
_SPORTS_RSS = {
    "NFL": ["https://www.cbssports.com/rss/headlines/nfl/",
            "https://sports.yahoo.com/nfl/rss.xml",
            "https://profootballtalk.nbcsports.com/feed/"],
    "College football": ["https://www.cbssports.com/rss/headlines/college-football/",
            "https://sports.yahoo.com/college-football/rss.xml"],
    "NBA": ["https://www.cbssports.com/rss/headlines/nba/",
            "https://sports.yahoo.com/nba/rss.xml"],
    "College basketball": ["https://www.cbssports.com/rss/headlines/college-basketball/",
            "https://sports.yahoo.com/college-basketball/rss.xml"],
    "MLB": ["https://www.cbssports.com/rss/headlines/mlb/",
            "https://sports.yahoo.com/mlb/rss.xml"],
    "NHL": ["https://www.cbssports.com/rss/headlines/nhl/",
            "https://sports.yahoo.com/nhl/rss.xml"],
    "MLS": ["https://www.cbssports.com/rss/headlines/soccer/",
            "https://sports.yahoo.com/soccer/rss.xml"],
}

def sports_rss_candidates(per_source=8, total=80):
    """Real game/event stories from CBS Sports, Yahoo Sports and NBC (ProFootballTalk), per league,
    for the leagues IN SEASON or in camp now. Diversifies games sourcing beyond ESPN. Each feed is
    fail-safe; a feed that errors is simply skipped. Tagged with its sport as the arc."""
    m = datetime.date.today().month
    out = []
    for sport, feeds in _SPORTS_RSS.items():
        inseas, camp = _SPORT_SEASON.get(sport, (set(), set()))
        if not (m in inseas or m in camp):
            continue
        for u in feeds:
            try:
                got = _rss_items(ET.fromstring(_fetch_bytes(u, ua=BROWSER_UA, timeout=12)),
                                 per_source, _outlet_name(u), sport)
            except Exception as e:
                print("    sports rss %s failed: %s" % (sport, str(e)[:55]))
                got = []
            for r in got:
                r["arc"] = sport
                out.append(r)
            if len(out) >= total:
                return out[:total]
    return out[:total]

def sports_news_candidates():
    """Combined real-games pool for the sports page: ESPN's API plus CBS/Yahoo/NBC RSS, deduped by
    URL. Guarantees actual sporting events - above all NFL and COLLEGE FOOTBALL in the fall - from
    SEVERAL popular outlets, independent of Google's drama-skewed 'SPORTS' topic."""
    out, seen = [], set()
    for r in (espn_news_candidates() + sports_rss_candidates()):
        k = _norm_url(r.get("url", ""))
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out

def sports_emphasis():
    """Season-aware sports emphasis for the current month: in-season sports lead, camp/
    preseason sports next, offseason sports get only major news."""
    m = datetime.date.today().month
    scored = []
    for s, (inseas, camp) in _SPORT_SEASON.items():
        if m in inseas:
            mult, tag = 1.0, "in season"
        elif m in camp:
            mult, tag = 0.8, "in camp/preseason"
        else:
            mult, tag = 0.15, "offseason"
        scored.append((_SPORT_POP[s] * mult, s, tag))
    scored.sort(key=lambda x: x[0], reverse=True)
    active = ", ".join("%s (%s)" % (s, tag) for _sc, s, tag in scored if tag != "offseason")
    off = ", ".join(s for _sc, s, tag in scored if tag == "offseason") or "none"
    month = datetime.date.today().strftime("%B")
    return ("\n\n===== SPORTS EMPHASIS (season-aware) =====\n"
            "AUDIENCE AND BUZZ FIRST: choose the hero and top stories by what actually draws the biggest "
            "AUDIENCE and online attention - NOT by 'it was a championship.' In the US the NFL and COLLEGE "
            "FOOTBALL dominate the fall (a single marquee Saturday college game pulls ~5 million viewers and "
            "there are dozens of them each week), with the NBA, MLB postseason, and genuinely huge events "
            "next. LOW-AUDIENCE leagues - the WNBA above all (a WNBA final draws ~1.5 million), plus minor or "
            "niche competitions - are NOT hero material even for their title games; a WNBA championship must "
            "NEVER lead over a big college-football or NFL weekend. Lead with the sport and the specific "
            "game or story the most fans are actually watching and talking about.\n"
            "FOOTBALL-SEASON HERO RULE: from September through the Super Bowl, the sports HERO must be an "
            "NFL or COLLEGE FOOTBALL story whenever one of real interest is available (a marquee game and "
            "its result, a playoff or title-race development, a major injury or trade with playoff stakes) - "
            "and one is available almost every day in season. SOCCER (MLS and international / Premier League "
            "/ Champions League) and other LOW-US-AUDIENCE sports must NOT take the hero over available NFL "
            "or college-football news - NOT even a big transfer or a national-team COACHING change (e.g. a "
            "USMNT coach leaving for a European club is NOT a hero over NFL). Foreign soccer earns the hero "
            "ONLY for a genuine once-in-years global peak actively underway (a World Cup knockout/final, the "
            "Olympics) - never routine transfer or coaching news. Judge the lead by actual US AUDIENCE, not "
            "global buzz.\n"
            "GAMES OVER DRAMA (hard rule): this is a SPORTS page about SPORT. Lead and fill it with actual "
            "COMPETITION - games and their results, matchups and previews, rankings, playoff and title races, "
            "standings, key performances, injuries with on-field stakes. OFF-FIELD DRAMA - locker-room feuds, "
            "social-media spats, press-conference quotes, celebrity/relationship gossip, contract sniping, "
            "coach-vs-player bickering, 'sources say' controversy - is NOT a lead and must stay a minor accent. "
            "NEVER let drama displace real games: if there is a full college-football or NFL slate, the hero "
            "and top stories are those GAMES, not a manufactured controversy. Specifically, do NOT let NFL "
            "off-field drama crowd out COLLEGE FOOTBALL games that are actually being played - in the fall, "
            "the week's marquee college matchups and results belong at the top alongside the NFL's, and a "
            "Saturday slate of ranked college games outranks midweek NFL soap opera. A drama story earns a slot "
            "only when it has genuine competitive consequence (a suspension that changes a playoff race); pure "
            "gossip gets little or nothing.\n"
            "Lead the page with sports that are IN SEASON or in training camp; give OFFSEASON "
            "leagues only MAJOR news (big trades, signings, firings, injuries, retirements) and never "
            "fill the page with offseason speculation or mock drafts. Priority order for %s, highest "
            "first: %s. OFFSEASON right now, keep to a MINIMUM: %s. Give the top in-season sports DEEP, "
            "detailed daily coverage - games, results, standings, races, key performances - and when a "
            "marquee sport is in camp or about to kick off (NFL and college football in late summer), "
            "treat camp battles, preseason games, rankings and previews as real, current news. In "
            "ADDITION give BROAD coverage of the wider sports world every cycle regardless of season - "
            "fans love sports generally, so always make room for the MAJOR events and milestones of "
            "smaller sports: tennis, golf, UFC/MMA (name the week's main event), boxing, cycling's grand "
            "tours, the Olympics, track and field, motorsport, and college or pro lacrosse (e.g. a "
            "playoff). ALWAYS surface any world record or historic milestone prominently. When a smaller "
            "sport is essentially the biggest thing happening that day or week (the Tour de France in "
            "July, a tennis or golf major, a title fight), give it real prominence for that stretch. "
            "TENNIS and GOLF are major sports but mostly DURING their big tournaments: cover golf's majors "
            "(during a major, the top-ten leaderboard and the story of the day) and tennis's Grand Slams, "
            "plus notable off-field news about big names (a Tiger Woods arrest, a major retirement). "
            "STAKES OVER TRIVIA: prefer stories with BROADER implications over isolated, low-impact items - "
            "how a result, trade, or injury shifts a pennant or playoff race, a title picture, or a team's "
            "whole season. If a key player is hurt, lead with what it means for the team's rotation/lineup "
            "and their playoff chances, not the injury in isolation. "
            "FAVOR WINNERS AND CONTENDERS: weight coverage toward winning teams, contenders, and title "
            "favorites over teams with losing records doing routine things - a World Series or title favorite "
            "snapping a losing streak beats a sub-.500 team's minor news. Marquee franchises and first-place "
            "teams get the edge for the hero and top billing. "
            "AMERICAN-AUDIENCE FILTER: cover the sports and teams US fans actually follow. EXCLUDE niche "
            "foreign sports that don't register with an American audience - e.g. a foreign national team's "
            "coaching hire (the Scottish national football team naming a manager), lower-division foreign "
            "leagues, or another country's domestic sports minutiae. WEIGHT BY POPULARITY in TOTAL NUMBER "
            "of stories: the page should visibly LEAD with the biggest US sports (they get the most slots "
            "and the deepest coverage), with smaller sports getting proportionally fewer - the overall mix "
            "must feel centered on the sports Americans follow most. INTERNATIONAL SOCCER is welcome IN "
            "PROPORTION: a marquee match or storyline, a big Champions League knockout, a US national-team "
            "result, or an American star (Pulisic) is good coverage - just don't let soccer dominate or "
            "crowd out the bigger US sports (automated 'Top headlines' feeds over-surface European/club "
            "soccer, so weight it down to its true share rather than mirroring the feed). A rough feel: no "
            "more than one or two soccer items on a normal day, more only when something genuinely big is "
            "happening (a World Cup, a major final). "
            "NO OFF-FIELD COMMERCE: skip player endorsement, sneaker/shoe, apparel, and other marketing or "
            "business/brand deals - readers come for the games and competition, not for who signed a shoe "
            "contract. Keep the focus on what happens on the field/court: results, races, trades, injuries, "
            "matchups, records, and the people playing. (Only a truly historic, record-shattering deal that "
            "is genuine national news is a rare exception.) "
            "Pick as hero the single biggest sports story of the day, weighted toward in-season action and "
            "toward the stakes and the teams that matter most.\n" % (month, active, off))

# ---- Live market strip (business page) --------------------------------------
# Real index/asset levels with the daily % move, fetched fresh every run (a live
# snapshot - a transient number, never retained for 3 days like a story). Data is
# pulled from Yahoo's public chart endpoint, but every quote's click-through goes
# to the WSJ market-data page, per site preference (WSJ over Yahoo).
WSJ_MARKET_DATA = "https://www.wsj.com/market-data"
MARKET_SYMBOLS = [
    ("S&P 500",   "^GSPC",   "index"),
    ("Dow",       "^DJI",    "index"),
    ("Nasdaq",    "^IXIC",   "index"),
    ("10-Yr",     "^TNX",    "yield"),
    ("Gold",      "GC=F",    "dollar"),
    ("Oil",       "CL=F",    "dollar"),
    ("Bitcoin",   "BTC-USD", "dollar"),
]

def _fmt_level(v, kind):
    if kind == "yield":
        return "%.2f%%" % v
    if kind == "dollar":
        return "$" + "{:,.2f}".format(v)
    return "{:,.2f}".format(v)

def market_quotes():
    """Current levels + daily change for the market strip. Returns a list of
    {name, value, change, changePct, up, url}; url is the WSJ market-data page so
    every quote clicks through to WSJ."""
    out = []
    for name, sym, kind in MARKET_SYMBOLS:
        try:
            raw = _fetch_bytes("https://query1.finance.yahoo.com/v8/finance/chart/" +
                               urllib.parse.quote(sym))
            meta = json.loads(raw)["chart"]["result"][0]["meta"]
            price = meta.get("regularMarketPrice")
            prev = meta.get("chartPreviousClose") or meta.get("previousClose")
            if price is None or not prev:
                continue
            chg = price - prev
            pct = (chg / prev * 100.0) if prev else 0.0
            change = ("{:+.2f}".format(chg) if kind == "yield" else "{:+,.2f}".format(chg))
            out.append({"name": name, "value": _fmt_level(price, kind), "change": change,
                        "changePct": "{:+.2f}%".format(pct), "up": chg >= 0,
                        "url": WSJ_MARKET_DATA})
        except Exception as e:
            print("    quote failed for %s: %s" % (sym, e))
    return out


# ---- Poll averages (politics page) ------------------------------------------
# Ballotpedia's Polling Index publishes 30-day polling averages, updated every
# weekday, and - unlike RCP, which hard-blocks automated requests - serves them to
# scripts (with a browser UA). We show the current numbers and link every figure to
# Ballotpedia. A live snapshot, refreshed each run and never retained like a story.
BALLOTPEDIA_POLLS = "https://ballotpedia.org/Ballotpedia's_Polling_Index:_Presidential_approval_rating"
RCP_APPROVAL = "https://www.realclearpolling.com/polls/approval/donald-trump/approval-rating"
RCP_GENERIC = "https://www.realclearpolling.com/polls/state-of-the-union/generic-congressional-vote"

# Ballotpedia's Cloudflare challenges datacenter IPs (CI runners AND public proxies), so
# the live fetch usually fails from the workflow even though a browser succeeds. When it
# does, fall back to the most recent known averages so the strip still shows REAL, dated
# numbers (linked to Ballotpedia for the current figures) instead of nothing. Refresh
# these occasionally - approval averages move slowly, so they stay accurate for a while.
# Generic congressional ballot (Dem vs Rep) - RealClearPolitics average, cited to RCP and
# refreshed live from Wikipedia's House-polling aggregators table. This dated snapshot is the
# safety net when the live parse is unavailable.
GENERIC_FALLBACK = {"name": "Generic Congressional Vote", "value": "Dem +7.7",
                    "sub": "", "url": RCP_GENERIC, "asOf": "Sep 23, 2026"}
POLL_FALLBACK = [
    {"name": "Trump Approval", "value": "39%/60%", "sub": "", "url": RCP_APPROVAL, "asOf": "Sep 23, 2026"},
    dict(GENERIC_FALLBACK),
]

# Backup approval source when the live Ballotpedia fetch is blocked (the CI runner case):
# Wikipedia's approval article carries an aggregators table with each tracker's CURRENT
# dated average - including Ballotpedia's own figure - and Wikipedia never bot-blocks a
# datacenter IP. So the headline approval number stays daily-fresh even from the runner.
WIKI_APPROVAL = "https://en.wikipedia.org/wiki/Opinion_polling_on_the_second_Donald_Trump_administration"
# Candidate Wikipedia articles that carry the RCP 2026 generic-ballot average in an aggregators
# table. Tried in order; the first that yields a plausible Dem/Rep pair wins.
WIKI_HOUSE = (
    "https://en.wikipedia.org/wiki/2026_United_States_House_of_Representatives_elections",
    "https://en.wikipedia.org/wiki/2026_United_States_elections",
)
_MONTHS = {"January": "Jan", "February": "Feb", "March": "Mar", "April": "Apr", "May": "May",
           "June": "Jun", "July": "Jul", "August": "Aug", "September": "Sep",
           "October": "Oct", "November": "Nov", "December": "Dec"}

def _short_date(d):
    for k, v in _MONTHS.items():
        d = d.replace(k, v)
    return d

def _wikipedia_trump_approval():
    """(approve, disapprove, date) from Wikipedia's aggregators table, preferring the
    Ballotpedia row so the cited source stays consistent; else any current aggregator."""
    raw = None
    for i in range(3):
        try:
            blob = _fetch_bytes(WIKI_APPROVAL, ua=BROWSER_UA, timeout=30).decode("utf-8", "ignore")
            if blob and len(blob) > 20000:
                raw = blob
                break
        except Exception as e:
            print("    wiki approval fetch try %d failed: %s" % (i + 1, str(e)[:70]))
        time.sleep(1.5 * (i + 1))
    if not raw:
        return None
    txt = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw)))
    row = r"\s+([A-Z][a-z]+ \d{1,2}, 20\d\d)\s+(\d{2}(?:\.\d)?)%\s+(\d{2}(?:\.\d)?)%"
    m = (re.search(r"Real Clear Politics" + row, txt)         # site's cited source
         or re.search(r"Ballotpedia" + row, txt)
         or re.search(r"(?:VoteHub|Silver Bulletin|Race to the WH|The Economist)" + row, txt))
    if not m:
        return None
    return (m.group(2), m.group(3), m.group(1))

def _wikipedia_generic_ballot():
    """(leader, margin, date) for the RealClearPolitics 2026 generic congressional ballot,
    read from the 2026 House-elections Wikipedia article (fetchable from any IP). Wikipedia
    renders the RCP aggregate row as e.g. 'Democrats +6.5% RealClearPolitics [76] <poll range>
    <as-of date> ...', so the party lead is the one cleanly paired value. leader is 'Dem'/'Rep'.
    Returns None if nothing plausible parses."""
    for url in WIKI_HOUSE:
        raw = None
        for i in range(2):
            try:
                blob = _fetch_bytes(url, ua=BROWSER_UA, timeout=30).decode("utf-8", "ignore")
                if blob and len(blob) > 20000:
                    raw = blob
                    break
            except Exception as e:
                print("    wiki generic-ballot fetch (%s) try %d failed: %s"
                      % (url.rsplit("/", 1)[-1][:30], i + 1, str(e)[:60]))
            time.sleep(1.2 * (i + 1))
        if not raw:
            continue
        flat = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw)))
        m = re.search(r"(Democrats|Republicans)\s*\+\s*(\d{1,2}(?:\.\d)?)%\s*RealClearPolitics(.{0,90})", flat)
        if not m:
            continue
        leader = "Dem" if m.group(1) == "Democrats" else "Rep"
        margin = float(m.group(2))
        dates = re.findall(r"[A-Z][a-z]+ \d{1,2}, 20\d\d", m.group(3))  # take the as-of (last) date
        if 0 <= margin <= 40:
            return (leader, margin, dates[-1] if dates else "")
    return None

def _fmt_margin(margin):
    return ("%.1f" % margin).rstrip("0").rstrip(".")   # 7.0 -> "7", 6.5 -> "6.5"

def _generic_ballot_item():
    """Generic Congressional Vote strip item. Pulls the RealClearPolitics generic-ballot average
    LIVE from Wikipedia's 2026 House-elections aggregator table (it carries RCP's paired Dem/Rep
    value with an as-of date, and is fetchable from any IP). Falls back to the dated GENERIC_FALLBACK
    only if the live fetch/parse fails."""
    gb = _wikipedia_generic_ballot()
    if gb:
        leader, margin, date = gb
        item = {"name": "Generic Congressional Vote",
                "value": "%s +%s" % (leader, _fmt_margin(margin)),
                "sub": "", "url": RCP_GENERIC}
        if date:
            item["asOf"] = _short_date(date)
        return item
    return dict(GENERIC_FALLBACK)

# Right Direction / Wrong Track. PRIMARY source is the RealClearPolitics "Direction of Country"
# AGGREGATE (a neutral multi-pollster average, BOTH right-direction and wrong-track). RCP blocks
# automated scraping of its interactive UI, but it SERVER-RENDERS the current average into the page
# HTML ("Right Direction 33.7% Wrong Track 59.9%") and that page - and RCP's JSON feeds - are
# reachable from a datacenter IP, so the runner can fetch it. FALLBACK is Rasmussen's public
# right-direction figure. Neither is ever a frozen pin - the dated DIRECTION_FALLBACK shows only if
# both live fetches fail.
RCP_DIRECTION_PAGE = "https://www.realclearpolling.com/polls/state-of-the-union/direction-of-country"
RASMUSSEN_DIRECTION = "https://www.rasmussenreports.com/public_content/politics/mood_of_america/right_direction_or_wrong_track"
DIRECTION_FALLBACK = {"name": "Right Direction", "value": "34%/60%", "sub": "", "url": RCP_DIRECTION_PAGE, "asOf": "Sep 24, 2026"}

def _rcp_direction():
    """(right-direction %, wrong-track %) as integers from RCP's 'Direction of Country' average.
    RCP server-renders the current aggregate into the page HTML, e.g. 'Right Direction 33.7% Wrong
    Track 59.9%'. Datacenter-fetchable. Returns None on failure."""
    raw = None
    for i in range(3):
        try:
            blob = _fetch_bytes(RCP_DIRECTION_PAGE, ua=BROWSER_UA, timeout=25).decode("utf-8", "ignore")
            if blob and len(blob) > 10000:
                raw = blob
                break
        except Exception as e:
            print("    rcp direction fetch try %d failed: %s" % (i + 1, str(e)[:70]))
        time.sleep(1.5 * (i + 1))
    if not raw:
        return None
    txt = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw)))
    rd = re.search(r"Right Direction\s*(\d{1,2}(?:\.\d)?)\s*%", txt)
    wt = re.search(r"Wrong Track\s*(\d{1,2}(?:\.\d)?)\s*%", txt)
    if not (rd and wt):
        return None
    rdv, wtv = round(float(rd.group(1))), round(float(wt.group(1)))
    if not (0 <= rdv <= 100 and 0 <= wtv <= 100):
        return None
    return (rdv, wtv)

def _rasmussen_direction():
    """(right-direction %, as-of date) from Rasmussen's public 'Right Direction or Wrong Track'
    lead, e.g. 'Thirty-five percent (35%) ... right direction ... week ending September 17, 2026'.
    Only the right-direction figure is public. Datacenter-fetchable. None on failure. FALLBACK
    source when the RCP aggregate can't be fetched."""
    raw = None
    for i in range(3):
        try:
            blob = _fetch_bytes(RASMUSSEN_DIRECTION, ua=BROWSER_UA, timeout=25).decode("utf-8", "ignore")
            if blob and len(blob) > 5000:
                raw = blob
                break
        except Exception as e:
            print("    rasmussen direction fetch try %d failed: %s" % (i + 1, str(e)[:70]))
        time.sleep(1.5 * (i + 1))
    if not raw:
        return None
    txt = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw)))
    m = re.search(r"\((\d{1,2})%\)\s*of\s*(?:Likely\s*)?U\.S\.\s*Voters?\s*(?:think|say|believe)[^.]*?right direction",
                  txt, re.I)
    if not m:
        return None
    pct = int(m.group(1))
    if not (0 <= pct <= 100):
        return None
    dm = re.search(r"week ending\s+([A-Z][a-z]+ \d{1,2},? 20\d\d)", txt, re.I)
    return (pct, dm.group(1) if dm else "")

def _direction_item():
    """Right Direction strip item. PRIMARY: RCP 'Direction of Country' aggregate (both numbers,
    live). FALLBACK: Rasmussen's public right-direction figure. Dated DIRECTION_FALLBACK only if
    both live sources fail - never a frozen pin."""
    rcp = _rcp_direction()
    if rcp:
        rdv, wtv = rcp
        return {"name": "Right Direction", "value": "%d%%/%d%%" % (rdv, wtv), "sub": "", "url": RCP_DIRECTION_PAGE}
    ras = _rasmussen_direction()
    if ras:
        pct, date = ras
        item = {"name": "Right Direction", "value": "%d%%" % pct, "sub": "", "url": RASMUSSEN_DIRECTION}
        if date:
            item["asOf"] = _short_date(date)
        return item
    return dict(DIRECTION_FALLBACK)

def _poll_backup(reason):
    """Live Ballotpedia unreachable/unparseable: refresh presidential-approval and the generic
    congressional ballot from Wikipedia, and Right Direction from Rasmussen - all fetchable from a
    datacenter IP - so the strip stays live even when Ballotpedia blocks the runner. Each figure
    falls back to its dated value only if its OWN live fetch fails; nothing is ever a frozen pin."""
    out = [dict(POLL_FALLBACK[0]), dict(POLL_FALLBACK[1])]   # approval + generic ballot only (both live via Wikipedia)
    wa = _wikipedia_trump_approval()
    if wa:
        appr, disappr, date = wa
        out[0] = {"name": "Trump Approval", "value": "%d%%/%d%%" % (round(float(appr)), round(float(disappr))),
                  "sub": "", "url": RCP_APPROVAL, "asOf": _short_date(date)}
    out[1] = _generic_ballot_item()          # RCP generic ballot, live via Wikipedia
    out.append(_direction_item())            # Right Direction, live via RCP (Rasmussen fallback)
    gb_live = out[1] != dict(GENERIC_FALLBACK)
    dir_live = out[2] != dict(DIRECTION_FALLBACK)
    live = ", ".join(x for x in (("approval" if wa else ""), ("generic ballot" if gb_live else ""),
                                 ("direction" if dir_live else "")) if x)
    STATUS["_polls"] = ("live via Wikipedia/Rasmussen: %s (%s)" % (live, reason) if live
                        else "fallback (%s; live backups also failed)" % reason)
    return out

def poll_averages():
    """Current Ballotpedia 30-day averages (presidential approval, congressional
    approval, direction of country). Returns [{name, value, sub, url, asOf?}]; every
    figure's click-through goes to Ballotpedia."""
    # Full browser-like headers + retries: datacenter IPs (CI runners) sometimes get a
    # bot challenge or an empty body from a plain fetch even though a browser succeeds.
    hdr = {"User-Agent": BROWSER_UA,
           "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
           "Accept-Language": "en-US,en;q=0.9", "Referer": "https://ballotpedia.org/"}
    raw, last = None, None
    for i in range(3):
        try:
            req = urllib.request.Request(BALLOTPEDIA_POLLS, headers=hdr)
            with urllib.request.urlopen(req, timeout=25) as r:
                blob = r.read()
            if blob and len(blob) > 5000:
                raw = blob.decode("utf-8", "ignore")
                break
            last = "short body (%d bytes)" % len(blob or b"")
        except Exception as e:
            last = e
        time.sleep(1.5 * (i + 1))
    if not raw:
        print("    poll averages: live fetch blocked (%s); trying Wikipedia backup" % str(last)[:60])
        return _poll_backup("live fetch blocked")
    text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw)))
    dm = re.search(r"presidential approval polling average \(([^)]+)\)", text, re.I)
    asof = dm.group(1) if dm else ""
    # Ballotpedia supplies presidential approval + direction-of-country; the generic
    # congressional ballot is NOT on this page and is fetched separately (RCP via Wikipedia).
    specs = [("Trump Approval", "Presidential approval", "disapprove")]
    out = []
    for label, metric, negword in specs:
        m = re.search(re.escape(metric) + r" \(average\):\s*Last 30 days\s*(\d{1,2})%\s*(\d{1,2})%", text)
        if not m:
            continue
        out.append({"name": label, "value": m.group(1) + "%/" + m.group(2) + "%",
                    "sub": "", "url": BALLOTPEDIA_POLLS})
    if not out:
        return _poll_backup("parse found 0")
    if asof:
        out[0]["asOf"] = asof
    # Strip order: approval (Ballotpedia) + generic ballot (RCP via Wikipedia) + Right Direction
    # (Rasmussen, live). Direction always comes from Rasmussen so its format is consistent every run.
    out.insert(1, _generic_ballot_item())
    out.append(_direction_item())
    STATUS["_polls"] = "%d fetched (live)" % len(out)
    return out


# ---- Social auto-poster (X / Twitter) ---------------------------------------
# Each daily run, scan the stories newly POSTED this cycle across every page, let
# Claude pick the 10 most interesting and draft a post for each, and publish them
# to X. Fully automated (no review) by design; a dry-run mode previews without
# posting, and a small state file guarantees a story is never posted twice.
SITE_URL = "https://duncanreport.com"
SOCIAL_STATE_PATH = os.path.join(ROOT, "social_state.json")
SOCIAL_MAX = 10

def _section_url(section):
    return SITE_URL if section == "main" else "%s/%s" % (SITE_URL, section)

def _load_social_state():
    try:
        with open(SOCIAL_STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"posted": {}}

def _save_social_state(st):
    try:
        with open(SOCIAL_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(st, f)
    except Exception as e:
        print("    social_state save failed:", e)

def _collect_new_stories(per_section, hours=22):
    """Stories posted to the site within the last `hours` (this cycle's new links),
    across all pages, deduped by URL."""
    now = now_ms()
    cutoff = now - hours * 3600 * 1000
    seen, out = set(), []
    for sec in SECTIONS:
        data = per_section.get(sec) or {}
        rows = []
        h = data.get("hero") or {}
        if h.get("headline") and h.get("url"):
            rows.append((h["headline"], h["url"], None))   # hero: always eligible as the day's lead
        for k in ("left", "center", "right"):
            for s in ((data.get("columns") or {}).get(k) or []):
                rows.append((s.get("headline"), s.get("url"), s.get("postedAt")))
        for g in (data.get("groups") or []):
            for s in (g.get("stories") or []):
                rows.append((s.get("headline"), s.get("url"), s.get("postedAt")))
        for headline, url, posted in rows:
            if not headline or not url or url in seen:
                continue
            if isinstance(posted, (int, float)) and posted < cutoff:
                continue   # retained from an earlier day - not "new this cycle"
            seen.add(url)
            out.append({"headline": headline, "url": url, "section": sec})
    return out

def draft_social_posts(cands, max_posts=SOCIAL_MAX):
    """Ask Claude to pick the `max_posts` most interesting new stories and draft a
    post for each. Returns [{text, url, section, headline}] with the section link
    already appended."""
    from anthropic import Anthropic
    client = Anthropic()
    idx = {"c%d" % i: c for i, c in enumerate(cands)}
    cj = json.dumps([{"id": "c%d" % i, "headline": c["headline"], "section": c["section"]}
                     for i, c in enumerate(cands)], ensure_ascii=False)
    system = ("You are the social editor for DuncanReport.com, a fast, spectrum-balanced news "
              "aggregator. From the CANDIDATE stories (all newly posted today) pick the %d MOST "
              "INTERESTING and shareable for X/Twitter and write one post for each. Rules: punchy and "
              "factual, NEVER clickbait or editorializing; no partisan slant - mix subjects and viewpoints "
              "across the picks; at most 1-2 relevant hashtags; keep each post UNDER 230 characters (a link "
              "is appended automatically - do NOT include any URL); vary the topics for breadth; never reveal "
              "that this is automated or AI-written. Return ONLY JSON: {\"posts\":[{\"id\":\"c3\",\"text\":\"...\"}]} "
              "with up to %d items, strongest first." % (max_posts, max_posts))
    msg = client.messages.create(model=working_model(client), max_tokens=4000, system=system,
                                 messages=[{"role": "user", "content": "CANDIDATES:\n" + cj}])
    text = "".join((getattr(b, "text", "") or "") for b in msg.content)
    d = extract_json(text) or {}
    posts = []
    for p in (d.get("posts") or [])[:max_posts]:
        c = idx.get(p.get("id"))
        t = (p.get("text") or "").strip()
        if not c or not t:
            continue
        if len(t) > 240:                      # leave room for the appended link (X counts URLs as 23)
            t = t[:237].rstrip() + "..."
        posts.append({"text": t + " " + _section_url(c["section"]),
                      "url": c["url"], "section": c["section"], "headline": c["headline"]})
    return posts

def post_to_x(posts, dry_run=False):
    """Publish drafted posts to X. Needs X_API_KEY/X_API_SECRET/X_ACCESS_TOKEN/
    X_ACCESS_SECRET in the environment. dry_run prints instead of posting."""
    creds = [os.environ.get(k) for k in
             ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")]
    if dry_run:
        print("  social DRY_RUN - would post %d tweets:" % len(posts))
        for p in posts:
            print("    - " + p["text"])
        return len(posts), "dry_run"
    if not all(creds):
        print("  social: X credentials not set; skipping post")
        return 0, "no creds"
    try:
        import tweepy
    except Exception:
        print("  social: tweepy not installed; skipping post")
        return 0, "no tweepy"
    client = tweepy.Client(consumer_key=creds[0], consumer_secret=creds[1],
                           access_token=creds[2], access_token_secret=creds[3])
    n = 0
    for p in posts:
        try:
            client.create_tweet(text=p["text"])
            n += 1
        except Exception as e:
            print("    tweet failed:", repr(e)[:160])
    print("  social: posted %d/%d tweets to X" % (n, len(posts)))
    return n, "ok"

# ---- Bluesky (AT Protocol / XRPC) --------------------------------------------
# Bluesky authenticates with a handle + an APP PASSWORD (never your main password), then posts
# via plain HTTP XRPC calls - no SDK needed. Each story becomes a post with an external link card
# (app.bsky.embed.external) so the headline is a rich, clickable card straight to the article.
# Credentials come from env: BLUESKY_HANDLE and BLUESKY_APP_PASSWORD (GitHub secrets), never code.
BSKY_HOST = "https://bsky.social"

def _bsky_session(handle, app_pw):
    body = json.dumps({"identifier": handle, "password": app_pw}).encode()
    req = urllib.request.Request(BSKY_HOST + "/xrpc/com.atproto.server.createSession",
                                 data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())

def _bsky_create_post(sess, text, link, title):
    rec = {"$type": "app.bsky.feed.post", "text": text[:300], "langs": ["en"],
           "createdAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")}
    if link:
        rec["embed"] = {"$type": "app.bsky.embed.external",
                        "external": {"uri": link, "title": (title or link)[:300], "description": ""}}
    body = json.dumps({"repo": sess["did"], "collection": "app.bsky.feed.post", "record": rec}).encode()
    req = urllib.request.Request(BSKY_HOST + "/xrpc/com.atproto.repo.createRecord", data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + sess["accessJwt"]})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())

def post_to_bluesky(posts, dry_run=False):
    """Publish the drafted posts to Bluesky. Needs BLUESKY_HANDLE + BLUESKY_APP_PASSWORD in env.
    The article link rides in a link card, so the appended section URL is stripped from the text."""
    handle = os.environ.get("BLUESKY_HANDLE") or "theduncanreport.bsky.social"
    app_pw = os.environ.get("BLUESKY_APP_PASSWORD")
    if dry_run:
        print("  social DRY_RUN - would post %d to Bluesky" % len(posts))
        return 0, "dry_run"
    if not (handle and app_pw):
        print("  social: Bluesky creds not set (need BLUESKY_HANDLE + BLUESKY_APP_PASSWORD); skipping")
        return 0, "no creds"
    try:
        sess = _bsky_session(handle, app_pw)
    except Exception as e:
        print("    bluesky auth failed:", repr(e)[:160])
        return 0, "auth failed"
    n = 0
    for p in posts:
        suffix = " " + _section_url(p["section"])
        text = p["text"][:-len(suffix)] if p["text"].endswith(suffix) else p["text"]   # link goes in the card
        try:
            _bsky_create_post(sess, text, p["url"], p.get("headline"))
            n += 1
            time.sleep(0.5)
        except Exception as e:
            print("    bluesky post failed:", repr(e)[:160])
    print("  social: posted %d/%d to Bluesky" % (n, len(posts)))
    return n, "ok"

def social_publish(per_section, enabled_run, max_posts=SOCIAL_MAX):
    """Orchestrate a social post: only when enabled and configured (X creds, Bluesky creds, or
    SOCIAL_ENABLE set). Posts up to `max_posts` still-unposted stories to X + Bluesky. Honors
    SOCIAL_DRY_RUN."""
    if not enabled_run:
        return
    if not (os.environ.get("SOCIAL_ENABLE") or os.environ.get("X_API_KEY")
            or os.environ.get("BLUESKY_APP_PASSWORD")):
        return   # feature stays off until credentials/flag are added
    dry = bool(os.environ.get("SOCIAL_DRY_RUN"))
    st = _load_social_state()
    posted = st.setdefault("posted", {})
    cands = [c for c in _collect_new_stories(per_section) if c["url"] not in posted]
    if not cands:
        print("  social: no new stories to post this cycle")
        return
    try:
        posts = draft_social_posts(cands, max_posts=max_posts)
    except Exception as e:
        print("  social: drafting failed:", repr(e)[:160])
        return
    if not posts:
        print("  social: nothing drafted")
        return
    try:
        with open(os.path.join(SITE, "social-preview.json"), "w", encoding="utf-8") as f:
            json.dump({"generatedAt": now_ms(), "dryRun": dry, "posts": posts}, f,
                      ensure_ascii=False, indent=2)
    except Exception:
        pass
    nx, _mx = post_to_x(posts, dry_run=dry)
    nb, _mb = post_to_bluesky(posts, dry_run=dry)
    n = nx + nb
    if not dry and n:
        now = now_ms()
        for p in posts:                      # mark all attempted so nothing re-posts
            posted[p["url"]] = now
        cut = now - 7 * 24 * 3600 * 1000     # prune old entries; stories live only 3 days
        st["posted"] = {u: t for u, t in posted.items() if t >= cut}
        _save_social_state(st)
    STATUS["_social"] = ("dry_run %d drafted" % len(posts)) if dry else ("posted X=%d Bluesky=%d" % (nx, nb))


def run_social_only():
    """Post-only run for the 6x/day schedule: load the CURRENT live pages and post the next batch of
    still-unposted stories to X + Bluesky - no curation, no deploy. Batch = SOCIAL_BATCH (default 2)."""
    try:
        batch = max(1, int(os.environ.get("SOCIAL_BATCH", "2")))
    except Exception:
        batch = 2
    per_section = {}
    for sec in SECTIONS:
        try:
            per_section[sec] = live_current(sec)
        except Exception as e:
            print("  social-only: could not load live %s: %s" % (sec, repr(e)[:120]))
            per_section[sec] = {}
    print("Social-only run: up to %d post(s) per platform this cycle." % batch)
    social_publish(per_section, enabled_run=True, max_posts=batch)


def sports_scoreboard(per_league=10, total=40):
    """Per league, show only the last game and the next game (plus anything live): the most
    recent day of FINALS (within the last 3 days - older finals like an old preseason game are
    dropped) and the soonest day of UPCOMING games (within ~5 days, so an off-season league's
    game months out is not shown). Live games first, then upcoming, then finals (old at bottom).
    A double-header shows both games of its day but still counts as that team's one game-day."""
    now = datetime.datetime.now(datetime.timezone.utc)
    def pdt(s):
        try:
            return datetime.datetime.fromisoformat((s or "").replace("Z", "+00:00"))
        except Exception:
            return None
    def when_note(note, dt):
        # Most leagues give a real kickoff time; soccer/MLS returns just "Scheduled". When the
        # ESPN note has no time, build one from the start datetime (ET, to match "PM ET" style),
        # adding the date if the game is not today.
        if note and any(c.isdigit() for c in note) and note.strip().lower() != "scheduled":
            return note
        if not dt:
            return note or "Scheduled"
        try:
            from zoneinfo import ZoneInfo
            et = dt.astimezone(ZoneInfo("America/New_York"))
            label = "ET"
        except Exception:
            et = dt; label = "UTC"
        t = et.strftime("%I:%M %p").lstrip("0")
        try:
            today_et = now.astimezone(ZoneInfo("America/New_York")).date()
        except Exception:
            today_et = now.date()
        if et.date() != today_et:
            return et.strftime("%a, %b ") + str(et.day) + " " + t + " " + label
        return t + " " + label
    def etday(d):    # approximate US-eastern calendar day, so a late night's slate stays together
        return int((d - datetime.timedelta(hours=4)).timestamp() // 86400)
    out = []
    for league, path in ESPN_LEAGUES.items():
        try:
            data = json.loads(_fetch_bytes(
                "https://site.web.api.espn.com/apis/site/v2/sports/%s/scoreboard" % path,
                timeout=15, ua=BROWSER_UA))
        except Exception as e:
            print("    espn %s failed: %s" % (league, e)); continue
        live, upcoming, finals = [], [], []
        for ev in (data.get("events") or []):
            try:
                comp = ev["competitions"][0]; cs = comp["competitors"]
                home = next(c for c in cs if c.get("homeAway") == "home")
                away = next(c for c in cs if c.get("homeAway") == "away")
                st = (ev.get("status") or {}).get("type") or {}
                state = st.get("state") or "pre"
                dt = pdt(ev.get("date"))
                g = {"league": league,
                     "home": home["team"].get("abbreviation") or home["team"].get("shortDisplayName") or "",
                     "away": away["team"].get("abbreviation") or away["team"].get("shortDisplayName") or "",
                     "state": "scheduled" if state == "pre" else state,
                     "note": st.get("shortDetail") or st.get("detail") or "", "_dt": dt}
                if state == "in":
                    g["homeScore"] = home.get("score"); g["awayScore"] = away.get("score"); live.append(g)
                elif state == "post":
                    if dt and (now - dt) < datetime.timedelta(days=3):
                        g["homeScore"] = home.get("score"); g["awayScore"] = away.get("score"); finals.append(g)
                elif dt and datetime.timedelta() <= (dt - now) < datetime.timedelta(days=5):
                    g["homeScore"] = None; g["awayScore"] = None
                    g["note"] = when_note(g["note"], dt); upcoming.append(g)
            except Exception:
                continue
        if finals:      # keep only the most recent final day
            md = max(etday(g["_dt"]) for g in finals)
            finals = [g for g in finals if etday(g["_dt"]) == md]
        if upcoming:    # keep only the soonest upcoming day
            sd = min(etday(g["_dt"]) for g in upcoming)
            upcoming = [g for g in upcoming if etday(g["_dt"]) == sd]
        for g in (live + upcoming + finals):
            g.pop("_dt", None); out.append(g)
    return out[:total]

CF_ACCOUNT_ID = "b2b76296956fb323c9573be5467c8037"
CF_SITE_TAG = "4bd359c547e34407a7d42aafe056f6f3"

def cloudflare_traffic(days=7):
    """Per-page views/visits from Cloudflare Web Analytics (RUM) via the GraphQL API.
    Returns None (dashboard shows 'not connected') if the token is absent or the call fails."""
    token = os.environ.get("CLOUDFLARE_ANALYTICS_TOKEN")
    if not token:
        return None
    now = datetime.datetime.utcnow()
    since = (now - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    until = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    query = ("query($a:String!,$s:String!,$since:Time!,$until:Time!){viewer{accounts(filter:{accountTag:$a})"
             "{rumPageloadEventsAdaptiveGroups(limit:500,orderBy:[count_DESC],"
             "filter:{datetime_geq:$since,datetime_leq:$until,siteTag:$s}){count sum{visits} dimensions{requestPath}}}}}")
    body = json.dumps({"query": query, "variables": {"a": CF_ACCOUNT_ID, "s": CF_SITE_TAG,
                                                      "since": since, "until": until}}).encode()
    req = urllib.request.Request("https://api.cloudflare.com/client/v4/graphql", data=body,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        resp = json.loads(urllib.request.urlopen(req, timeout=20).read())
    except Exception as e:
        print("  cloudflare traffic fetch failed:", e); return None
    if resp.get("errors"):
        print("  cloudflare graphql errors:", str(resp["errors"])[:300]); return None
    try:
        groups = resp["data"]["viewer"]["accounts"][0]["rumPageloadEventsAdaptiveGroups"]
    except Exception:
        return None
    pathmap = {"/": "main", "/index.html": "main", "/sports": "sports", "/world": "world",
               "/markets": "markets", "/politics": "politics", "/life-culture": "life-culture"}
    out = {s: {"views": 0, "visits": 0} for s in SECTIONS}
    out["_days"] = days
    for g in groups:
        p = ((g.get("dimensions") or {}).get("requestPath") or "").rstrip("/") or "/"
        sec = pathmap.get(p)
        if not sec:
            continue
        out[sec]["views"] += int(g.get("count") or 0)
        out[sec]["visits"] += int((g.get("sum") or {}).get("visits") or 0)
    return out



SUPPRESS = json.loads(r"""
{
 "urls": ["https://www.nbcnews.com/politics/2026-primary-elections/national",
          "https://www.cnbc.com/2026/10/30/iran-trump-hormuz-oil-middle-east-.html"],
 "domains": [],
 "keywords": []
}
""")

def _suppressed(url, text=""):
    u = (url or "").lower(); t = (text or "").lower()
    if u and any(u == x.lower() for x in SUPPRESS.get("urls", [])):
        return True
    if u and any(dom.lower() in u for dom in SUPPRESS.get("domains", [])):
        return True
    if t and any(kw.lower() in t for kw in SUPPRESS.get("keywords", [])):
        return True
    return False

_NONSTORY_PATHS = {"", "/home", "/home-page", "/homepage", "/home.page", "/index.html", "/index.htm",
    "/latest", "/news", "/world", "/politics", "/business", "/markets", "/opinion", "/sports", "/us",
    "/world-news", "/elections"}
# Path SEGMENTS that mark a listing/index page (an author, tag, topic or section index), never an
# article - e.g. realclearinvestigations.com/authors/barbie_nadeau, site.com/tag/iran, /category/x.
_NONSTORY_SEGMENTS = {"authors", "author", "tag", "tags", "topic", "topics", "category", "categories",
    "section", "sections", "people", "contributor", "contributors", "columnist", "columnists",
    "staff", "byline", "bylines", "profile", "search", "about"}

def _is_story_url(url):
    """True only if the URL looks like an actual ARTICLE, not an outlet homepage or a bare section
    front (e.g. online.wsj.com/home-page, foxnews.com/politics). Conservative - fails OPEN (keeps the
    link) when unsure, so real stories are never dropped; it only rejects clear non-stories."""
    try:
        p = urllib.parse.urlparse(url or "")
    except Exception:
        return True
    if not p.netloc:
        return True
    path = (p.path or "").rstrip("/").lower()
    if path in _NONSTORY_PATHS and not p.query:
        return False
    segs = [s for s in path.split("/") if s]
    if any(s in _NONSTORY_SEGMENTS for s in segs):
        return False   # author/tag/topic/category/search index - a listing page, not a story
    # a real item has a slug (hyphen/underscore), a digit (date/id), 2+ path segments, OR a query that
    # identifies specific content (youtube.com/watch?v=..., ...?id=..., ?story=...).
    if p.query or "-" in path or "_" in path or any(ch.isdigit() for ch in path) or len(segs) >= 2:
        return True
    return False   # bare single-word path, no slug/digit/query -> a section front, not a story

_FASHION_KW = ("fashion", "runway", "couture", "designer", "menswear", "red carpet", "met gala",
    "catwalk", "streetwear", "capsule collection", "wardrobe", "stylist", "sartorial", "haute",
    "handbag", "fashion week", "milan fashion", "paris fashion", "style icon", "dress code")

def _is_fashion(headline):
    h = (headline or "").lower()
    return any(k in h for k in _FASHION_KW)

def cap_fashion(data, limit=1):
    """Life & Culture: fashion is a MINOR accent, never a whole section. Keep at most `limit`
    fashion story on the entire page and drop any fashion-dominated panel (survivors of a
    collapsed panel move to the columns)."""
    n = [0]
    def keep(headline):
        if not _is_fashion(headline):
            return True
        if n[0] < limit:
            n[0] += 1
            return True
        return False
    keep((data.get("hero") or {}).get("headline"))     # a fashion hero uses the allowance
    cols = data.get("columns") or {}
    overflow, new_groups = [], []
    for g in (data.get("groups") or []):
        stories = [s for s in (g.get("stories") or []) if keep(s.get("headline"))]
        if len(stories) >= 2:
            new_groups.append({**g, "stories": stories})
        else:
            overflow.extend(stories)                    # collapsed panel -> columns
    data["groups"] = new_groups
    for k in ("left", "center", "right"):
        cols[k] = [s for s in (cols.get(k) or []) if keep(s.get("headline"))]
    for s in overflow:
        k = min(("left", "center", "right"), key=lambda c: len(cols.get(c) or []))
        cols.setdefault(k, []).append(s)
    data["columns"] = cols
    return data

# Hard-paywall / metered outlets: the article usually can't be read without a subscription. We
# still crawl them for headlines and as a signal, but when the SAME story is available free we
# link that instead. NYT and WaPo ARE included here (their walls are hard for most readers) - the
# gift/unlock links that DO work are exempted per-URL in _is_paywalled below, so a valid NYT
# gift link stays while a bare nytimes.com/washingtonpost.com link is swapped for a free source.
PAYWALL_DOMAINS = {"wsj.com", "ft.com", "bloomberg.com", "economist.com", "barrons.com",
    "thetimes.com", "thetimes.co.uk", "telegraph.co.uk", "seekingalpha.com", "foreignpolicy.com",
    "newyorker.com", "investors.com", "nikkei.com", "theinformation.com",
    "nytimes.com", "washingtonpost.com", "theatlantic.com", "latimes.com", "bostonglobe.com",
    "wired.com", "businessinsider.com", "foreignaffairs.com", "technologyreview.com", "hbr.org",
    "newsday.com", "thedailybeast.com", "vanityfair.com", "wsj.net",
    # Mostly-paywalled Substacks: still crawled as a signal of what's being discussed, but
    # linked via a free same-subject article (or dropped) rather than sending readers to a wall.
    "thefp.com", "slowboring.com", "racket.news", "thedispatch.com",
    "andrewsullivan.substack.com", "piratewires.com", "persuasion.community"}

# A URL on a walled domain is treated as FREE when it carries a publisher gift/unlock token, or
# is an archive mirror (a full free copy). This keeps working NYT/WaPo gift links live.
_FREE_MARKERS = ("unlocked_article_code=", "gift=", "giftcode=", "shared_access_code=",
                 "unlock=", " unlocked", "?gift", "&gift")
_ARCHIVE_HOSTS = ("archive.ph", "archive.is", "archive.today", "archive.md", "webcache.googleusercontent.com")

# Glenn Greenwald is a special case: we push his FREE posts heavily, but he does put some
# posts (mostly video / subscriber Q&As) behind a wall. Rather than block his whole Substack,
# we ask Substack's public posts API which specific posts are paid ("audience" != "everyone")
# and treat ONLY those as paywalled. If the API is unreachable we fail OPEN (link it) - his
# written articles are almost always free and the user wants him featured.
_GREENWALD_PAID = None   # None = not loaded yet; a set() once loaded
def _greenwald_paid_paths():
    global _GREENWALD_PAID
    if _GREENWALD_PAID is not None:
        return _GREENWALD_PAID
    paid = set()
    try:
        raw = _fetch_bytes("https://greenwald.substack.com/api/v1/posts?limit=50",
                           timeout=15, ua=BROWSER_UA)
        for p in json.loads(raw):
            if (p.get("audience") or "everyone") != "everyone":
                cu = p.get("canonical_url") or ""
                path = urllib.parse.urlparse(cu).path.rstrip("/")
                if path:
                    paid.add(path)
    except Exception:
        pass
    _GREENWALD_PAID = paid
    return paid

def _is_paywalled(url):
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc.lower().replace("www.", "")
    except Exception:
        return False
    low = (url or "").lower()
    if any(a in host for a in _ARCHIVE_HOSTS):      # archive mirror = a full free copy
        return False
    if any(mk in low for mk in _FREE_MARKERS):      # publisher gift / unlock token = readable
        return False
    if host == "greenwald.substack.com":   # only his KNOWN paid posts are walled
        return parsed.path.rstrip("/") in _greenwald_paid_paths()
    if host in PAYWALL_DOMAINS:            # exact host, e.g. andrewsullivan.substack.com
        return True
    return _regdom(url) in PAYWALL_DOMAINS  # registered domain, e.g. wsj.com

# ---- Gift-link cache -------------------------------------------------------
# Outlets like NYT / WaPo / The Atlantic publish "gift" or "unlock" links that read fully
# without a subscription. Those links are PER-ARTICLE (and expire), so we can't keep one
# reusable link per outlet - but we CAN remember every gift link the engine sees, keyed by the
# exact article, and reuse it when that same walled article turns up as a lead. That lets the
# page lead with the original outlet instead of swapping to a lesser free source.
GIFT_LINKS_PATH = os.path.join(ROOT, "gift_links.json")
_GIFT_MARKER_TOKENS = ("unlocked_article_code=", "gift=", "giftcode=", "shared_access_code=", "unlock=")

def _has_gift_token(url):
    low = (url or "").lower()
    return any(mk in low for mk in _GIFT_MARKER_TOKENS)

def _article_key(url):
    """Identity of an article independent of query string, so a bare link and its gift variant
    map to the same key (e.g. 'nytimes.com/2026/08/09/nyregion/...')."""
    try:
        return _regdom(url) + urllib.parse.urlparse(url).path.rstrip("/").lower()
    except Exception:
        return ""

def load_gift_links():
    """Load the saved gift links, pruning any older than 14 days (gift links go stale)."""
    try:
        with open(GIFT_LINKS_PATH, encoding="utf-8") as f:
            d = json.load(f)
        cutoff = now_ms() - 14 * 86400 * 1000
        return {k: v for k, v in d.items() if isinstance(v, dict) and (v.get("ts") or 0) >= cutoff}
    except Exception:
        return {}

def save_gift_links(store):
    try:
        with open(GIFT_LINKS_PATH, "w", encoding="utf-8") as f:
            json.dump(store, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print("  gift-link store save failed:", str(e)[:80])

def harvest_gift_links(data, store):
    """Record every gift/unlock link present on the page, keyed by article, for later reuse."""
    def note(u):
        if u and _has_gift_token(u):
            k = _article_key(u)
            if k:
                store[k] = {"url": u, "ts": now_ms()}
    h = data.get("hero") or {}
    note(h.get("url"))
    for sl in (h.get("sublinks") or []):
        note(sl.get("url"))
    for k in ("left", "center", "right"):
        for s in ((data.get("columns") or {}).get(k) or []):
            note(s.get("url"))
    for g in (data.get("groups") or []):
        for s in (g.get("stories") or []):
            note(s.get("url"))

def _saved_gift_link(url, store):
    """A saved gift version of THIS exact article, if we have one (and it isn't the url itself)."""
    if not store:
        return None
    e = store.get(_article_key(url))
    g = e.get("url") if isinstance(e, dict) else None
    return g if (g and g != url and _has_gift_token(g)) else None

def _find_free_alternative(headline):
    """Search for the SAME story from a non-paywalled outlet; return a free article URL or None.
    Uses the Google News <source url> to skip paywalled outlets without decoding each link. A
    topical guard requires the candidate's title to share >=2 key terms with our headline, so a
    vague query can't pull in an unrelated free article (e.g. a game piece for 'the escape')."""
    q = _sig_query(headline, 6)
    key = set(w.lower() for w in q.split())
    if len(key) < 2:
        return None                       # too vague to match safely - caller drops instead
    root = _gnews_get(GNEWS % urllib.parse.quote(q + " when:4d"))
    if root is None:
        return None
    for it in root.iter("item"):
        src = it.find("source")
        src_url = src.get("url") if src is not None else ""
        if src_url and _is_paywalled(src_url):
            continue
        link = (it.findtext("link") or "").strip()
        if not link:
            continue
        ctitle = (it.findtext("title") or "").lower()
        if sum(1 for k in key if k in ctitle) < 2:   # must genuinely be the same story
            continue
        real = decode_gnews(link) if "news.google.com" in link else link
        if real and not _is_paywalled(real):
            return real
    return None

def _free_sublink(hero):
    """First hero sublink that isn't paywalled (a free angle on the SAME story) - used to
    rescue a walled hero so the lead is never a paywall."""
    for sl in (hero.get("sublinks") or []):
        u = sl.get("url")
        if u and not _is_paywalled(u):
            return u
    return None

# Live paywall confirmation: actually FETCH the article and look for gating signals in the page,
# so a paywalled outlet that isn't on our domain list still can't become the hero. The strongest
# signal is schema.org's own per-article flag isAccessibleForFree:false (publishers set it for
# SEO even while gating the body); plus explicit "subscribe to continue" gates and a locked
# content tier. We only flag CLEAR gates to avoid demoting a genuinely free article by mistake.
_PAYWALL_HTML_MARKERS = (
    '"isaccessibleforfree":false', '"isaccessibleforfree": false',
    '"isaccessibleforfree":"false"', '"isaccessibleforfree": "false"',
    'content_tier" content="locked"', 'content_tier" content="premium"',
    'subscribe to continue reading', 'to continue reading, subscribe',
    'this article is for subscribers', 'this content is for subscribers',
    'subscribe to read the full', 'to read the full story, subscribe',
    'subscribe to keep reading', 'subscribe now to keep reading', 'sign in to keep reading',
    'register to continue reading', 'to continue reading, sign in',
    'data-testid="paywall"', 'id="paywall"')

def _confirm_free_article(url, timeout=10):
    """Fetch the article and check for paywall signals. Returns True (confirmed readable/free),
    False (confirmed gated), or None (couldn't fetch / can't tell)."""
    try:
        html = _fetch_bytes(url, ua=BROWSER_UA, timeout=timeout).decode("utf-8", "ignore").lower()
    except Exception:
        return None
    if not html or len(html) < 500:
        return None
    return not any(mk in html for mk in _PAYWALL_HTML_MARKERS)

def _hero_is_readable(url):
    """A hero link is acceptable only if it's not a known paywall domain AND a live read of the
    page does not CONFIRM a paywall (an unreachable page is allowed - we can't prove it's gated)."""
    if not url or _is_paywalled(url):
        return False
    return _confirm_free_article(url) is not False

def _newest_free_story(data, confirm=True, cap=8):
    """The freshest story on the page (columns or panels) that is free - not on a paywall domain
    and, when `confirm`, live-verified as readable. Used to give the page a FREE lead when the
    chosen hero is behind a wall. Live-checks at most `cap` candidates newest-first."""
    cands = []
    cols = data.get("columns") or {}
    for pool in [cols.get(k) or [] for k in ("left", "center", "right")] + \
                [(g.get("stories") or []) for g in (data.get("groups") or [])]:
        for s in pool:
            if s.get("url") and not _is_paywalled(s["url"]):
                cands.append(s)
    cands.sort(key=lambda s: s.get("postedAt") or s.get("timestamp") or 0, reverse=True)
    if not confirm:
        return cands[0] if cands else None
    for s in cands[:cap]:
        if _confirm_free_article(s["url"]) is not False:   # readable or unverifiable (not gated)
            return s
    return cands[0] if cands else None

def _drop_story_url(data, url):
    """Remove any story with this url from the columns and panels (so a promoted hero isn't
    also duplicated in the body)."""
    cols = data.get("columns") or {}
    for k in ("left", "center", "right"):
        cols[k] = [s for s in (cols.get(k) or []) if s.get("url") != url]
    data["columns"] = cols
    ng = []
    for g in (data.get("groups") or []):
        st = [s for s in (g.get("stories") or []) if s.get("url") != url]
        if st:
            ng.append({**g, "stories": st})
    data["groups"] = ng

def replace_paywalled(data, cap=16, gift_store=None, live_cap=25):
    """For any hard-paywalled link: first use a saved GIFT link for that exact article if we
    have one (keeps the original outlet); else swap in a same-subject article from a FREE source
    (our headline is kept). If nothing free exists, DROP the story from the body rather than link
    a paywall. The HERO is never dropped and never left walled: gift link, else a free same-story
    article, else promoted to one of its own free sublinks."""
    n = [0]
    lv = [0]
    def keep(s, is_hero=False):
        # Whole body guarded: the paywall swap does live fetches (article reads, Google News
        # decoding) that can fail late in a run (e.g. a 429 rate-limit on the shared CI IP). A
        # failure here must NEVER crash the build - fall back to keeping the story's original link.
        try:
            u = s.get("url")
            if not u:
                return True
            walled = _is_paywalled(u)
            if not walled and not _has_gift_token(u) and lv[0] < live_cap:
                # INDIVIDUAL VERIFICATION: for a body story NOT on the static paywall list, fetch the
                # article and treat it as walled ONLY if the page CONFIRMS a paywall (schema.org
                # isAccessibleForFree:false, a subscribe gate, etc.). Fail OPEN on anything we can't
                # read, so a genuinely free story is never dropped by mistake. Budgeted by live_cap.
                lv[0] += 1
                if _confirm_free_article(u, timeout=6) is False:
                    walled = True
            if not walled:
                return True
            gift = _saved_gift_link(u, gift_store)
            if gift:
                s["url"] = gift           # read-through gift link for this same article
                return True
            if n[0] >= cap:
                return is_hero            # over budget: keep hero, drop body (no search)
            n[0] += 1
            alt = _find_free_alternative(s.get("headline") or s.get("text"))
            if alt:
                s["url"] = alt
                return True
            return is_hero                # no free version: keep hero, drop the body story
        except Exception as e:
            print("    paywall check skipped for a story (%s)" % str(e)[:70])
            return True                   # keep the original link rather than crash the run
    hero = data.get("hero") or {}
    hu = hero.get("url")
    # The lead must never be a wall. Reject it if it's a known paywall DOMAIN, or if a live READ of
    # the page confirms a paywall (catches gated outlets not on our list). A saved gift link is
    # trusted (it's the unlock) and not re-read.
    hero_walled = bool(hu) and (_is_paywalled(hu) or
                                (not _has_gift_token(hu) and _confirm_free_article(hu) is False))
    if hero_walled:
        gift = _saved_gift_link(hu, gift_store)
        if gift:
            hero["url"] = gift        # lead with the original outlet via its gift (unlock) link
        else:
            n[0] += 1
            # A free same-story article or a free sublink - each confirmed actually readable.
            alt = _find_free_alternative(hero.get("headline") or hero.get("text"))
            if not (alt and _hero_is_readable(alt)):
                fs = _free_sublink(hero)
                alt = fs if (fs and _hero_is_readable(fs)) else None
            if alt:
                hero["url"] = alt
            else:
                # Nothing free/readable for this story -> promote the freshest confirmed-readable
                # story on the page as the hero so the lead NEVER goes to a wall. Walled one dropped.
                repl = _newest_free_story(data)
                if repl:
                    _drop_story_url(data, repl.get("url"))
                    data["hero"] = {"headline": repl.get("headline"), "url": repl.get("url"),
                                    "sublinks": [], "postedAt": repl.get("postedAt") or now_ms()}
                    hero = data["hero"]
                    print("    promoted a readable free story to hero (chosen lead was paywalled):", (hu or "")[:70])
                else:
                    print("    WARNING: paywalled hero and no free story to promote:", hu[:90])
    if hero.get("sublinks"):
        # Sublinks carry short descriptive text (a weak search query), so DROP any walled
        # sublink rather than risk an off-topic swap - the free ones remain as related angles.
        hero["sublinks"] = [sl for sl in hero["sublinks"]
                            if not (sl.get("url") and _is_paywalled(sl.get("url")))]
    cols = data.get("columns") or {}
    overflow = []
    for k in ("left", "center", "right"):
        cols[k] = [s for s in (cols.get(k) or []) if keep(s)]
    new_groups = []
    for g in (data.get("groups") or []):
        st = [s for s in (g.get("stories") or []) if keep(s)]
        if len(st) >= 2:
            new_groups.append({**g, "stories": st})
        else:
            overflow.extend(st)       # collapsed panel -> move survivor(s) to a column
    data["groups"] = new_groups
    for s in overflow:
        k = min(("left", "center", "right"), key=lambda c: len(cols.get(c) or []))
        cols.setdefault(k, []).append(s)
    data["columns"] = cols
    return data

def apply_suppress(data):
    """Remove any suppressed article/domain/keyword from a page (hero, sublinks, groups,
    columns). If the hero itself is suppressed, promote the top remaining story so the page
    is never left blank, and unset heroSetDate so the next run picks a fresh hero cleanly."""
    def bad(s):
        return (_suppressed(s.get("url"), s.get("headline") or s.get("text"))
                or not _is_story_url(s.get("url")))   # also drop homepage/section-front links (not a story)
    cols = data.get("columns") or {}
    for k in ("left", "center", "right"):
        cols[k] = [s for s in (cols.get(k) or []) if not bad(s)]
    data["columns"] = cols
    groups = []
    for g in (data.get("groups") or []):
        st = [s for s in (g.get("stories") or []) if not bad(s)]
        if st:
            groups.append({**g, "stories": st})
    data["groups"] = groups
    hero = data.get("hero") or {}
    if hero.get("sublinks"):
        hero["sublinks"] = [sl for sl in hero["sublinks"] if not bad(sl)]
    if hero.get("liveUpdates"):
        hero["liveUpdates"] = [lu for lu in hero["liveUpdates"] if not _suppressed(lu.get("url"), lu.get("source"))]
    for g in (data.get("groups") or []):
        if g.get("editorials"):
            g["editorials"] = [ed for ed in g["editorials"] if not _suppressed(ed.get("url"), ed.get("source"))]
    if hero.get("url") and _suppressed(hero.get("url"), hero.get("headline")):
        repl = next((cols[k][0] for k in ("left", "center", "right") if cols.get(k)), None)
        if repl:
            data["hero"] = {"headline": repl["headline"], "url": repl["url"], "sublinks": []}
        else:
            data["hero"] = {}
        data["heroSetDate"] = None
    return data

# ---- Externalized hand-added content (edit these JSON files, not the code) ----------------------
# manual_picks.json  = pinned articles per section; extra_narratives.json = additive standing arcs.
# Both are loaded here, validated, and FAIL-SAFE: a missing/invalid file or bad entry is skipped
# with a warning and never breaks the build. Add via the files directly or the 'Add pick' Action.
EXTRA_NARRATIVES_PATH = os.path.join(ROOT, "extra_narratives.json")

def _merge_extra_narratives():
    """Additively merge hand-added arcs into NARRATIVES, leaving the built-in list untouched."""
    try:
        with open(EXTRA_NARRATIVES_PATH, encoding="utf-8") as f:
            extra = json.load(f)
    except FileNotFoundError:
        return
    except Exception as e:
        print("  extra_narratives.json invalid - ignoring:", repr(e)[:160]); return
    if not isinstance(extra, dict):
        return
    n = 0
    for sec, arcs in extra.items():
        if sec not in set(SECTIONS) or not isinstance(arcs, list):
            continue
        for a in arcs:
            if isinstance(a, dict) and a.get("arc") and a.get("q"):
                NARRATIVES.setdefault(sec, []).append({"arc": a["arc"].strip(), "q": a["q"].strip()})
                n += 1
    if n:
        print("  merged %d extra narrative arc(s) from extra_narratives.json" % n)

_merge_extra_narratives()

MANUAL_PICKS_PATH = os.path.join(ROOT, "manual_picks.json")

def _load_manual_picks():
    """Load hand-placed picks from manual_picks.json (per-section lists of
    {headline, url, added, [photo], [hero], [feature], [sublinks], [image]}). An `image` is a direct
    image-URL override for the hero photo (used when a story matches the current hero). Fail-safe."""
    try:
        with open(MANUAL_PICKS_PATH, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        print("  manual_picks.json invalid - ignoring all picks this run:", repr(e)[:160])
        return {}
    if not isinstance(raw, dict):
        print("  manual_picks.json must be an object keyed by section - ignoring")
        return {}
    out, valid = {}, set(SECTIONS)
    today = datetime.date.today().isoformat()
    for sec, picks in raw.items():
        if sec not in valid or not isinstance(picks, list):
            continue
        clean = []
        for p in picks:
            if not isinstance(p, dict):
                continue
            if p.get("panel") and isinstance(p.get("stories"), list):     # focus-section (titled panel)
                sts = [{"headline": (s.get("headline") or "").strip(), "url": (s.get("url") or "").strip()}
                       for s in p["stories"] if isinstance(s, dict) and s.get("url") and s.get("headline")]
                if len(sts) >= 2:
                    clean.append({"panel": p["panel"].strip(), "added": (p.get("added") or today), "stories": sts})
                else:
                    print("  manual_picks: panel '%s' in %s needs 2+ stories - skipped" % (p.get("panel"), sec))
                continue
            url = (p.get("url") or "").strip()
            headline = (p.get("headline") or "").strip()
            if not url or not headline:
                print("  manual_picks: skipping entry missing url/headline in %s" % sec)
                continue
            entry = {"headline": headline, "url": url, "added": (p.get("added") or today)}
            _img = (p.get("image") or "").strip()
            if _img:                                  # optional hero-image override (direct image URL)
                entry["image"] = _img
            for k in ("hero", "photo", "feature"):
                if p.get(k):
                    entry[k] = True
            if isinstance(p.get("sublinks"), list):
                sls = [{"text": (sl.get("text") or "").strip(), "url": (sl.get("url") or "").strip()}
                       for sl in p["sublinks"] if isinstance(sl, dict) and sl.get("url")]
                if sls:
                    entry["sublinks"] = sls
            clean.append(entry)
        if clean:
            out[sec] = clean
    return out

MANUAL_PICKS = _load_manual_picks()

def apply_manual_picks(section, data):
    """Inject hand-placed articles directly onto a page (guaranteed to appear). Each shows for
    3 days from its \"added\" date, then ages off. A pick with \"hero\": true is FORCED as the
    lead (replacing the curated hero and any duplicate of it in the columns/panels)."""
    now = now_ms()
    for p in (MANUAL_PICKS.get(section) or []):
        try:
            y, m, d = [int(x) for x in p["added"].split("-")]
            added = int(datetime.datetime(y, m, d).timestamp() * 1000)
        except Exception:
            added = now
        if p.get("panel"):                       # focus-section: inject a titled group of related stories
            if now - added >= THREE_DAYS_MS:
                continue
            urls = {s.get("url") for s in (p.get("stories") or []) if s.get("url")}
            if not urls:
                continue
            cols = data.setdefault("columns", {})
            for k in ("left", "center", "right"):     # de-dupe: pull these stories out of columns/panels
                cols[k] = [s for s in (cols.get(k) or []) if s.get("url") not in urls]
            regrouped = []
            for g in (data.get("groups") or []):
                st = [s for s in (g.get("stories") or []) if s.get("url") not in urls]
                if st:
                    regrouped.append({**g, "stories": st})
            gstories = [{"headline": s["headline"], "url": s["url"], "timestamp": added,
                         "postedAt": added + 86400000 - 1} for s in p["stories"] if s.get("url")]
            regrouped.insert(0, {"title": p["panel"], "stories": gstories})   # focus section leads the panels
            data["groups"] = regrouped
            continue
        url = p.get("url")
        if not url or now - added >= THREE_DAYS_MS:
            continue
        if p.get("image") and not p.get("hero"):
            # IMAGE OVERRIDE (no re-pinning): if this pick carries a direct image URL and its story
            # is the CURRENT hero, swap in that photo. Fixes a wrong/mismatched hero image without
            # forcing the lead; if that story isn't the hero (it rolled over), it harmlessly no-ops.
            _h = data.get("hero") or {}
            if _h.get("url") == url:
                _h["image"] = p["image"]
                data["hero"] = _h
                print("    manual hero-image override applied for %s" % section)
            continue
        if p.get("hero"):
            # A hero pick leads ONLY on the day it was added - never a permanent pin. After that day
            # curation owns the hero again, so the lead rotates normally.
            if (p.get("added") or "") != datetime.date.today().isoformat():
                continue
            # De-dupe: drop this story anywhere it already appears, then force it as the lead.
            cols = data.setdefault("columns", {})
            for k in ("left", "center", "right"):
                cols[k] = [s for s in (cols.get(k) or []) if s.get("url") != url]
            regrouped = []
            for g in (data.get("groups") or []):
                st = [s for s in (g.get("stories") or []) if s.get("url") != url]
                if st:
                    regrouped.append({**g, "stories": st})
            data["groups"] = regrouped
            _prev = data.get("hero") or {}
            data["hero"] = {"headline": p["headline"], "url": url,
                            "sublinks": [dict(sl) for sl in (p.get("sublinks") or [])]}
            if p.get("image"):
                data["hero"]["image"] = p["image"]                   # honor an image override on a hero pick
            if _prev.get("url") == url and _prev.get("postedAt"):
                data["hero"]["postedAt"] = _prev["postedAt"]         # same lead: keep its age clock
            data["heroSetDate"] = datetime.date.today().isoformat()  # lock it in for the day
            continue
        cols = data.setdefault("columns", {})
        seen = any(s.get("url") == url for k in ("left", "center", "right") for s in (cols.get(k) or []))
        for g in (data.get("groups") or []):
            seen = seen or any(s.get("url") == url for s in (g.get("stories") or []))
        if seen:
            continue
        # Rank the pick near the TOP on its add-day (postedAt = end of that day, so it sits above the
        # day's news), then let it sink naturally as newer stories arrive on following days. `timestamp`
        # stays at the add-date, which drives the 3-day expiry so it never lingers for many days.
        item = {"headline": p["headline"], "url": url, "timestamp": added,
                "postedAt": added + 86400000 - 1}
        if p.get("photo"):
            item["photo"] = True      # apply_column_images self-hosts this story's og:image
        if p.get("feature"):
            item["feature"] = True    # dark-red bold emphasis
        cols.setdefault("left", []).insert(0, item)
    return data
def build_metrics(per_section, target, traffic=None):
    now = now_ms()
    out = {"generatedAt": now, "target": target,
           "model": _WORKING_MODEL or MODEL, "keyPresent": bool(os.environ.get("ANTHROPIC_API_KEY")),
           "cadence": {"curation": "daily 08:00 Central (13:00 UTC)", "review": "biweekly, 1st & 15th"},
           "trafficProvider": ("Cloudflare Web Analytics" if traffic else None),
           "trafficDays": (traffic or {}).get("_days"), "sections": {}}
    for sec in SECTIONS:
        data = per_section.get(sec) or {}
        cols = data.get("columns") or {}
        flat = []
        for k in ("left", "center", "right"):
            flat += cols.get(k) or []
        for g in (data.get("groups") or []):
            flat += g.get("stories") or []
        hero = data.get("hero") or {}
        fresh = sum(1 for s in flat if now - (s.get("timestamp") or now) < 24 * 3600 * 1000)
        sb = data.get("scoreboard") or []
        sb_counts = {"live": sum(1 for g in sb if g.get("state") == "in"),
                     "scheduled": sum(1 for g in sb if g.get("state") == "scheduled"),
                     "final": sum(1 for g in sb if g.get("state") == "post")}
        out["sections"][sec] = {
            "content": {"lastUpdated": data.get("lastUpdated"),
                        "stories": len(flat) + (1 if hero.get("headline") else 0),
                        "clusters": len(data.get("groups") or []),
                        "fresh24h": fresh, "aging": len(flat) - fresh},
            "hero": {"headline": hero.get("headline"), "setDate": data.get("heroSetDate")},
            "detected": [{"label": d["label"], "outlets": d["outlets"], "trend": d["trend"],
                          "size": d["size"], "score": d["score"]}
                         for d in (DETECTED.get(sec) or [])],
            "health": {"status": STATUS.get(sec, "not run this cycle")},
            "scoreboard": (sb_counts if sec == "sports" else None),
            "marketsStrip": ("live quotes + daily % (links to WSJ market-data)" if sec == "markets" else None),
            "traffic": ((traffic or {}).get(sec) if traffic else None),
            "config": {
                "outlets": {"count": len(DOMAINS.get(sec, [])), "list": DOMAINS.get(sec, [])},
                "arcs": [{"arc": a["arc"], "q": a["q"]} for a in NARRATIVES.get(sec, [])],
                "drudgeSource": sec == "main",
                "limits": {"retentionDays": 3, "heroOncePerDay": True,
                           "heroOverride": "a dominant breaking story can replace the hero mid-day",
                           "newPerRun": {"perHour": NEW_PER_HOUR, "min": NEW_MIN, "max": NEW_MAX},
                           "candidatePoolCap": 95, "breakingWindow": "2 days", "arcWindow": "12 days",
                           "thinkingBudget": 6000, "maxTokens": 16000}},
        }
    return out


def propose_arcs(client, section, current_names, headlines):
    system = ("You are refining the standing 'narrative arcs' for the DuncanReport.com '%s' page. An arc is a "
              "recurring story theme the page hunts every cycle, defined by a Google News search query. Given the "
              "CURRENT arcs and a sample of recent headlines from this page's world, propose NEW arcs that clearly "
              "recur in the headlines but are NOT already covered by a current arc. For each: a short arc name, a "
              "Google News search query (use OR and quoted phrases), and a one-line rationale. Return ONLY JSON: "
              '{"proposed":[{"arc":"..","q":"..","why":".."}]} with 4-8 items.' % section)
    user = "CURRENT ARCS: %s\n\nRECENT HEADLINES:\n- %s" % (", ".join(current_names), "\n- ".join(headlines[:120]))
    base = dict(model=working_model(client), max_tokens=4000, system=system,
                messages=[{"role": "user", "content": user}])
    try:
        msg = client.messages.create(thinking={"type": "enabled", "budget_tokens": 3000}, **base)
    except Exception:
        msg = client.messages.create(**base)
    text = "".join((getattr(b, "text", "") or "") for b in msg.content)
    d = extract_json(text) or {}
    return d.get("proposed") or []


def narrative_review():
    """Every cycle it runs: list each page's current arcs and propose new ones based on what is
    actually recurring in that page's crawl but is not yet covered."""
    from anthropic import Anthropic
    client = Anthropic()
    out = {"generatedAt": now_ms(), "sections": {}}
    for sec in SECTIONS:
        proposed = []
        try:
            pool = narrative_candidates(sec) + google_news_candidates(sec)[:40]
            if sec == "main":
                try:
                    pool += drudge_candidates()
                except Exception:
                    pass
            heads = [c["title"] for c in pool]
            proposed = propose_arcs(client, sec, [a["arc"] for a in NARRATIVES.get(sec, [])], heads)
            print("  review %s: %d proposed" % (sec, len(proposed)))
        except Exception as e:
            print("  review failed for %s: %s" % (sec, e))
        out["sections"][sec] = {"current": [{"arc": a["arc"], "q": a["q"]} for a in NARRATIVES.get(sec, [])],
                                "proposed": proposed}
    return out


def _preserve_review():
    """Keep the last review.json alive across the site rebuild (site/ is wiped each run)."""
    try:
        raw = _fetch_bytes(LIVE + "/review.json", timeout=15)
        with open(os.path.join(SITE, "review.json"), "wb") as f:
            f.write(raw)
    except Exception:
        pass


# ===================== LEFT/RIGHT BALANCE TALLY (rolling 7 days) =====================
# Outlet-lean map used for the public balance figure. EDITABLE - adjust freely as you refine who
# counts as left vs right. Only clearly-leaning outlets count toward the 50/50; INDEPENDENT-class
# voices are shown separately and excluded, and neutral wires (AP/Reuters/AFP) are not counted.
# Entries may be a registered domain (foxnews.com) OR a full host (greenwald.substack.com).
LEAN_MAP = {
    "L": {"cnn.com", "msnbc.com", "nytimes.com", "washingtonpost.com", "npr.org", "politico.com",
          "nbcnews.com", "abcnews.go.com", "abcnews.com", "cbsnews.com", "theguardian.com",
          "democracynow.org", "vox.com", "slate.com", "motherjones.com", "thenation.com",
          "newrepublic.com", "theatlantic.com", "huffpost.com", "dailykos.com", "salon.com",
          "thedailybeast.com", "mediaite.com", "axios.com", "time.com", "bbc.com", "bbc.co.uk",
          "pbs.org", "propublica.org", "thebulwark.com", "zeteo.com", "rollingstone.com",
          "vanityfair.com", "newyorker.com", "latimes.com", "theconversation.com",
          "heathercoxrichardson.substack.com", "dailymail.com"},
    "R": {"foxnews.com", "foxbusiness.com", "fox.com", "washingtontimes.com", "nypost.com",
          "breitbart.com", "dailycaller.com", "washingtonexaminer.com", "dailywire.com",
          "newsmax.com", "realclearpolitics.com", "realclearinvestigations.com", "realclearpolicy.com",
          "realclearpolling.com", "realclearworld.com", "realcleardefense.com", "realclearmarkets.com",
          "thefederalist.com", "nationalreview.com", "spectator.org", "freebeacon.com",
          "townhall.com", "theblaze.com", "justthenews.com", "notthebee.com", "babylonbee.com",
          "westernjournal.com", "wnd.com", "zerohedge.com", "pjmedia.com", "hotair.com",
          "redstate.com", "thepostmillennial.com", "americanthinker.com", "dailymail.co.uk",
          "dailysignal.com", "thecentersquare.com", "theblaze.com", "justthenews.com", "townhall.com",
          "nypost.com", "wsj.com", "reason.com", "city-journal.org", "commentarymagazine.com",
          "theamericanconservative.com"},
    "ind": {"greenwald.substack.com", "racket.news", "taibbi.substack.com", "natesilver.net",
            "silverbulletin.com", "thefp.com", "bariweiss.substack.com", "andrewsullivan.substack.com",
            "persuasion.community", "commonsense.news", "jonathanturley.org"},
}

def _story_lean(url):
    """'L' / 'R' / 'ind' for a story URL, or None for neutral wires and unclassified outlets."""
    try:
        host = urllib.parse.urlparse(url).netloc.lower().split(":")[0]
    except Exception:
        return None
    host = host[4:] if host.startswith("www.") else host
    rd = _regdom(url)
    for tag in ("ind", "L", "R"):                 # independents win over lean
        s = LEAN_MAP[tag]
        if host in s or rd in s:
            return tag
    return None

def count_leans(data):
    """Tally the page's stories by outlet lean (hero + panels + columns)."""
    urls = []
    hero = data.get("hero") or {}
    if hero.get("url"):
        urls.append(hero["url"])
    cols = data.get("columns") or {}
    for k in ("left", "center", "right"):
        for s in (cols.get(k) or []):
            if s.get("url"):
                urls.append(s["url"])
    for g in (data.get("groups") or []):
        for s in (g.get("stories") or []):
            if s.get("url"):
                urls.append(s["url"])
    c = {"L": 0, "R": 0, "ind": 0}
    for u in urls:
        t = _story_lean(u)
        if t:
            c[t] += 1
    return c

def balance_backfill(section, data, pool, margin=1):
    """Balance by ADDITION, never removal. On main/politics, if the curated page skews left, pull
    UNUSED right-leaning candidates from the SAME pool the curator saw and add them to the columns
    until left count ~ right count. No left story is ever dropped - we only add real right-outlet
    coverage that was already gathered. If the pool simply doesn't have enough right-leaning stories
    that day (right outlets covered less), it adds what exists and stops - honest partial balance,
    never padded or faked. `pool` is the candidate list (dicts with url/title/ts)."""
    if section not in ("main", "politics"):
        return data
    c = count_leans(data)
    need = c["L"] - c["R"] - margin
    if need <= 0:
        return data
    used = set()
    hero = data.get("hero") or {}
    if hero.get("url"):
        used.add(hero["url"])
    cols = data.setdefault("columns", {"left": [], "center": [], "right": []})
    for k in ("left", "center", "right"):
        for s in (cols.get(k) or []):
            if s.get("url"):
                used.add(s["url"])
    for g in (data.get("groups") or []):
        for s in (g.get("stories") or []):
            if s.get("url"):
                used.add(s["url"])
    extra = [p for p in (pool or [])
             if p.get("url") and p["url"] not in used and _is_story_url(p["url"]) and _story_lean(p["url"]) == "R"]
    extra.sort(key=lambda p: p.get("ts") or 0, reverse=True)      # freshest right coverage first
    added = 0
    for p in extra:
        if added >= need:
            break
        k = min(("left", "center", "right"), key=lambda kk: len(cols.get(kk) or []))
        cols.setdefault(k, []).insert(0, {"headline": p.get("title") or "", "url": p["url"],
                                          "timestamp": p.get("ts") or now_ms(), "postedAt": now_ms()})
        used.add(p["url"])
        added += 1
    if added or need > 0:
        print("  balance-backfill[%s]: added %d right-leaning stories (was L=%d R=%d; pool right avail=%d)"
              % (section, added, c["L"], c["R"], len(extra)))
    return data

BALANCE_PATH = os.path.join(ROOT, "balance_history.json")

def rolling_balance(section, counts):
    """Record today's per-section lean counts and return the rolling 7-day totals (L, R, ind).
    Persisted to balance_history.json (committed back by the workflow, like gift_links.json)."""
    today = datetime.date.today().isoformat()
    try:
        with open(BALANCE_PATH, encoding="utf-8") as f:
            hist = json.load(f)
    except Exception:
        hist = {}
    hist.setdefault(today, {})[section] = counts        # idempotent: overwrite today's entry
    cutoff = (datetime.date.today() - datetime.timedelta(days=29)).isoformat()  # keep 30 days incl today
    hist = {d: v for d, v in hist.items() if d >= cutoff}
    try:
        with open(BALANCE_PATH, "w", encoding="utf-8") as f:
            json.dump(hist, f, indent=2)
    except Exception as e:
        print("    balance history save failed: %s" % e)
    L = R = I = 0
    for _d, v in hist.items():
        sc = v.get(section) or {}
        L += sc.get("L", 0); R += sc.get("R", 0); I += sc.get("ind", 0)
    return L, R, I

def _trailing_split(section, include_today=False):
    """Read the rolling L/R history for a section and return (pctLeft, pctRight, L, R) for the
    trailing 30 days. Lets the daily prompt SEE the current standing so it can tilt this cycle's
    marginal slots toward the under-represented side and let the average realign over time.
    Returns None when there isn't enough history to steer by (avoids chasing noise)."""
    today = datetime.date.today().isoformat()
    try:
        with open(BALANCE_PATH, encoding="utf-8") as f:
            hist = json.load(f)
    except Exception:
        return None
    L = R = 0
    for d, v in hist.items():
        if not include_today and d == today:   # steer by the standing BEFORE today's run
            continue
        sc = v.get(section) or {}
        L += sc.get("L", 0); R += sc.get("R", 0)
    tot = L + R
    if tot < 20:
        return None
    return (round(100 * L / tot), round(100 * R / tot), L, R)

def attach_balance(section, data):
    """Compute the rolling 7-day L/R balance for this page and attach it as data['balance'] so the
    front end can show it in the footer. Only for the ideologically balanced pages."""
    L, R, I = rolling_balance(section, count_leans(data))
    tot = L + R
    data["balance"] = {"left": L, "right": R, "independent": I, "days": 30, "total": tot,
                       "pctLeft": (round(100 * L / tot) if tot else None),
                       "pctRight": (round(100 * R / tot) if tot else None)}
    print("  balance[%s] 30-day: L=%d R=%d ind=%d" % (section, L, R, I))
    return data

def _write_section(sec, data):
    """Write one section's stories.json into the site bundle and, if it has real content,
    refresh its dated archive snapshot. Used by the build loop and the hero-image safeguard."""
    dest = os.path.join(SITE, "stories.json") if sec == "main" else os.path.join(SITE, sec, "stories.json")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    if _has_real_content(data):
        adest = os.path.join(ROOT, "archive", datetime.date.today().isoformat(),
                             "main.json" if sec == "main" else "%s.json" % sec)
        os.makedirs(os.path.dirname(adest), exist_ok=True)
        with open(adest, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

def verify_hero_images(per_section):
    """END-OF-RUN SAFEGUARD for hero images, which have failed randomly for days: a mid-run
    Google rate-limit or a publisher 403 leaves hero.img False (grey placeholder) or writes a
    broken file. Now that the whole run is done and the request burst has cooled, re-verify every
    section's hero and REPAIR any that is missing, broken, or whose flag disagrees with its file -
    retrying through the robust hero pipeline (hero/sublinks, then Google->Bing related coverage).
    Only the sections it repairs are rewritten. Records STATUS['_hero_images'] for the health log."""
    okc, fixed, still = 0, [], []
    for sec in SECTIONS:
        data = per_section.get(sec) or {}
        hero = data.get("hero") or {}
        if not (hero.get("headline") or hero.get("url")):
            continue                                    # empty page - nothing to verify
        dest = _img_dest(sec)
        if hero.get("img") and _valid_image(dest):
            okc += 1
            continue                                    # already good and consistent
        # Broken/missing/inconsistent -> retry (twice, with a short cooldown between).
        for attempt in range(2):
            try:
                ensure_hero_image(sec, data)
            except Exception as e:
                print("    hero re-fetch error (%s):" % sec, str(e)[:80])
            if hero.get("img") and _valid_image(dest):
                break
            time.sleep(2)
        if hero.get("img") and _valid_image(dest):
            fixed.append(sec)
        else:
            hero["img"] = False                         # leave a clean placeholder state
            try:
                if os.path.exists(dest):
                    os.remove(dest)
            except Exception:
                pass
            still.append(sec)
        _write_section(sec, data)                       # persist the corrected flag/file
    msg = "%d ok" % okc
    if fixed:
        msg += "; repaired: " + ", ".join(fixed)
    if still:
        msg += "; still without a photo: " + ", ".join(still)
    STATUS["_hero_images"] = msg
    print("  hero-image verify:", msg)
    return fixed, still

def build():
    target = (os.environ.get("SECTION", "all") or "all").strip().lower()
    if target in ("social-only", "social"):        # 6x/day post-only schedule: no curation, no deploy
        run_social_only()
        return
    review_mode = target in ("narrative-review", "review", "arcs-review")
    if target in ("deploy-only", "deploy", "none", "site") or review_mode:
        targets = []
        print(("Narrative-review" if review_mode else "Deploy-only") + ": no article curation this run.")
    else:
        targets = SECTIONS if target in ("", "all") else [target]
        print("Refreshing:", ", ".join(targets))
    if os.path.exists(SITE):
        shutil.rmtree(SITE)
    os.makedirs(SITE)
    src = os.path.join(ROOT, "index.html")
    if not os.path.isfile(src):
        raise SystemExit("ERROR: index.html missing from repo root.")
    shutil.copy2(src, os.path.join(SITE, "index.html"))
    for extra in ("favicon.ico", "dashboard.html", "review.html", "archive.html",
                  "about.html", "contact.html", "privacy.html", "terms.html", "how-we-curate.html",
                  "grants.html", "ads.txt",
                  "mockup1.html", "mockup2.html", "mockup3.html"):   # noindex sandboxes for previewing changes
        p = os.path.join(ROOT, extra)
        if os.path.isfile(p):
            shutil.copy2(p, os.path.join(SITE, extra))
    # Cloudflare Pages Functions (e.g. /api/quotes live-quote proxy). Copied into the deployed
    # site so `wrangler pages deploy site` picks them up. Function routes take precedence over the
    # _redirects SPA catch-all below, so /api/* runs the function rather than serving index.html.
    fdir = os.path.join(ROOT, "functions")
    if os.path.isdir(fdir):
        shutil.copytree(fdir, os.path.join(SITE, "functions"), dirs_exist_ok=True)
    with open(os.path.join(SITE, "_redirects"), "w", encoding="utf-8") as f:
        f.write("/*    /index.html   200\n")

    per_section = {}
    sb_debug = "n/a"
    gift_store = load_gift_links()       # remembered gift/unlock links, reused for walled leads
    # Cooldown between curated sections: a section's crawl is a burst of Google News requests, and
    # firing the next burst immediately is what trips the shared-IP rate limit that used to wipe
    # every section after the first. Pausing lets Google's per-IP window reset. Only applied
    # between sections we actually curate (not preserved/deploy-only), and never before the first.
    _SECTION_COOLDOWN = 25
    _curated_any = False
    for sec in SECTIONS:
        if sec in targets:
            if _curated_any:
                print("  cooldown %ds before curating %s (rate-limit avoidance)" % (_SECTION_COOLDOWN, sec))
                time.sleep(_SECTION_COOLDOWN)
            _curated_any = True
        data = data_for(sec, sec in targets)
        data = apply_manual_picks(sec, data)
        data = apply_suppress(data)
        harvest_gift_links(data, gift_store)   # learn any gift links on this page before swapping
        # Live paywall verification is EXPENSIVE (it fetches each article). Only run it for sections
        # we actually CURATE this run; preserved/deploy-only content was already vetted when it was
        # curated, so skip it there (live_cap=0). This keeps a redeploy fast (~1-2 min) instead of
        # spending many minutes re-fetching hundreds of already-checked article pages every push.
        data = replace_paywalled(data, gift_store=gift_store, live_cap=(25 if sec in targets else 0))
        data = enforce_panel_purity(data)      # strip off-topic/padded stories from panels (deterministic)
        if sec == "life-culture":
            data = cap_fashion(data)     # at most one fashion item, never a fashion panel
        if sec == "sports":
            try:
                sb = sports_scoreboard()
                sb_debug = "%d games" % len(sb)
                if sb:
                    data["scoreboard"] = sb
                    print("  scoreboard: %d games" % len(sb))
            except Exception as e:
                sb_debug = "error: " + repr(e)[:160]
                print("  scoreboard fetch failed:", e)
        if sec == "markets":
            try:
                mq = market_quotes()
                if mq:
                    data["markets"] = mq
                    print("  market quotes: %d (WSJ-linked)" % len(mq))
                else:
                    data.pop("markets", None)   # never show stale prices
            except Exception as e:
                data.pop("markets", None)
                print("  market quotes fetch failed:", e)
        if sec == "politics":
            try:
                pv = poll_averages()
                if pv:
                    data["polls"] = pv
                    print("  poll averages: %d (Ballotpedia)" % len(pv))
                else:
                    data.pop("polls", None)   # never show stale poll numbers
            except Exception as e:
                data.pop("polls", None)
                print("  poll averages fetch failed:", e)
        ensure_hero_image(sec, data)            # self-host the hero photo + set hero.img flag
        data = apply_column_images(sec, data)   # self-host Drudge-style column photos (5 minus ads)
        _scrub_drudge(data)                     # strip false "Drudge" attribution (non-drudgereport links)
        if sec in ("main", "politics"):
            if STATUS.get(sec) == "curated-live":
                # Balance the FINAL merged page by ADDITION: pull unused right-leaning candidates from
                # this run's pool into the columns until ~50/50. Runs on the whole displayed page (fresh
                # + carryover), not just the small fresh slice - never drops any left coverage.
                data = balance_backfill(sec, data, _LAST_POOL.get(sec))
            attach_balance(sec, data)           # rolling 30-day L/R tally -> data['balance'] (footer)
        # Write the section + refresh its dated archive snapshot (skipped for empty pages so a
        # bad run never overwrites a good same-day snapshot).
        _write_section(sec, data)
        print("  wrote", sec)
        per_section[sec] = data

    save_gift_links(gift_store)          # persist harvested gift links for future walled leads

    # ---- hero-image safeguard: recheck every hero now the run has cooled, repair any broken ----
    try:
        verify_hero_images(per_section)
    except Exception as e:
        print("  hero-image verify failed:", repr(e)[:160])

    # ---- health check: flag anything that broke so the workflow can alert on it ----
    problems = []; warnings = []
    for _s, _st in STATUS.items():
        if _s.startswith("_"):     # auxiliary markers (polls, social) are non-fatal - never fail the run
            continue
        _l = str(_st).lower()
        if "failed" in _l or "credit" in _l or "error" in _l:
            # A section whose fresh curation failed but which still has real (preserved) content has
            # COMPLETED the update from last-good data - that's a warning, not a run failure. Only a
            # genuinely empty page (handled below) or no-model (handled below) is a hard problem.
            if _s in SECTIONS and _has_real_content(per_section.get(_s) or {}):
                warnings.append("%s: fresh curation failed, kept preserved content (%s)" % (_s, str(_st)[:120]))
            else:
                problems.append("%s: %s" % (_s, str(_st)[:160]))
    for _s in SECTIONS:
        if not _has_real_content(per_section.get(_s) or {}):
            problems.append("%s page is EMPTY" % _s)
    if isinstance(sb_debug, str) and sb_debug.startswith("error"):
        warnings.append("sports scoreboard fetch: %s" % sb_debug[:120])   # auxiliary; page still has stories
    if targets and os.environ.get("ANTHROPIC_API_KEY") and not _WORKING_MODEL:
        problems.append("no working Anthropic model (API key / credit / model problem)")
    critical = [p for p in problems if "EMPTY" in p]     # a broken/empty page must NOT go live
    ok = not problems
    deployable = not critical
    # SUCCESS CONFIRMATION: the run "completed the update" if the site can deploy AND every page
    # carries real content (freshly curated OR preserved last-good). updated/preserved say which.
    updated   = [s for s in SECTIONS if STATUS.get(s) == "curated-live"]
    preserved = [s for s in SECTIONS if (s in targets and STATUS.get(s) != "curated-live")]
    all_populated = all(_has_real_content(per_section.get(s) or {}) for s in SECTIONS)
    completed = bool(deployable and all_populated)
    if completed:
        print("RUN COMPLETE: update will deploy. freshly curated=%s%s"
              % (updated or "[]", ("  |  preserved-fallback=%s" % preserved) if preserved else ""))
    else:
        print("RUN INCOMPLETE: %s" % ("; ".join(critical) if critical else "site not deployable"))
    if warnings:
        print("WARNINGS (%d, non-fatal):" % len(warnings))
        for _w in warnings:
            print("  ! %s" % _w)
    if problems:
        print("HEALTH: %d problem(s)%s:" % (len(problems),
              "" if deployable else "  <-- INCLUDES A BROKEN PAGE; deploy will be blocked"))
        for _p in problems:
            print("  - %s" % _p)
    elif not warnings:
        print("HEALTH: all good")

    # ---- provider usage: which news providers actually returned data this run ----
    STATUS["_providers"] = ("google=%d bing=%d gdelt=%d"
                            % (PROVIDER_HITS["google"], PROVIDER_HITS["bing"], PROVIDER_HITS["gdelt"]))
    print("PROVIDERS this run: %s  (gdelt>0 or high bing = Google was flaky and fallbacks fired)"
          % STATUS["_providers"])

    # ---- social auto-post ----
    # Posting is normally owned by the separate 6x/day 'social-only' schedule (which persists
    # social_state across runs so nothing repeats). The main build only posts if explicitly told to
    # via SOCIAL_IN_BUILD, to avoid double-posting.
    if os.environ.get("SOCIAL_IN_BUILD"):
        try:
            social_publish(per_section, target in ("", "all"))
        except Exception as e:
            print("social step failed:", repr(e)[:160])

    with open(os.path.join(SITE, "status.json"), "w", encoding="utf-8") as f:
        json.dump({"model_default": MODEL, "model_used": _WORKING_MODEL,
                   "key_present": bool(os.environ.get("ANTHROPIC_API_KEY")),
                   "target": os.environ.get("SECTION", "all"), "scoreboard": sb_debug,
                   "ok": ok, "deployable": deployable, "completed": completed,
                   "updated": updated, "preserved": preserved,
                   "problems": problems, "warnings": warnings,
                   "critical": critical, "sections": STATUS}, f, indent=2)

    try:
        traffic = cloudflare_traffic()
    except Exception as e:
        traffic = None; print("  traffic fetch error:", e)
    with open(os.path.join(SITE, "metrics.json"), "w", encoding="utf-8") as f:
        json.dump(build_metrics(per_section, target, traffic), f, ensure_ascii=False, indent=2)
    print("  wrote metrics.json (traffic: %s)" % ("yes" if traffic else "no"))

    if review_mode and os.environ.get("ANTHROPIC_API_KEY"):
        try:
            rv = narrative_review()
            with open(os.path.join(SITE, "review.json"), "w", encoding="utf-8") as f:
                json.dump(rv, f, ensure_ascii=False, indent=2)
            print("  wrote review.json")
        except Exception as e:
            print("  narrative review failed:", e)
            _preserve_review()
    else:
        _preserve_review()

    # ---- daily public archive: add today's hero images, refresh the manifest, publish it ----
    archive_root = os.path.join(ROOT, "archive")
    os.makedirs(archive_root, exist_ok=True)
    tdir = os.path.join(archive_root, datetime.date.today().isoformat())
    if os.path.isdir(tdir):
        for sec in SECTIONS:
            img = _img_dest(sec)
            if os.path.exists(img):
                shutil.copy2(img, os.path.join(tdir, "main.jpg" if sec == "main" else "%s.jpg" % sec))
    dates = sorted([d for d in os.listdir(archive_root)
                    if re.match(r"\d{4}-\d{2}-\d{2}$", d) and os.path.isdir(os.path.join(archive_root, d))],
                   reverse=True)
    with open(os.path.join(archive_root, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"dates": dates, "sections": SECTIONS, "updated": now_ms()}, f, indent=2)
    shutil.copytree(archive_root, os.path.join(SITE, "archive"), dirs_exist_ok=True)
    print("  archive: %d day(s)" % len(dates))

    # ---- sitemap.xml for search engines (regenerated each build so lastmod stays fresh) ----
    _today = datetime.date.today().isoformat()
    _pages = [("/", "daily", "1.0"), ("/sports", "daily", "0.8"), ("/world", "daily", "0.8"),
              ("/markets", "daily", "0.8"), ("/politics", "daily", "0.8"), ("/life-culture", "daily", "0.8"),
              ("/archive.html", "daily", "0.4"), ("/about.html", "monthly", "0.3"), ("/contact.html", "monthly", "0.3"),
              ("/privacy.html", "monthly", "0.2"), ("/terms.html", "monthly", "0.2"), ("/how-we-curate.html", "monthly", "0.4"),
              ("/grants.html", "monthly", "0.5")]
    _sm = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for _loc, _cf, _pri in _pages:
        _sm.append("  <url><loc>%s%s</loc><lastmod>%s</lastmod><changefreq>%s</changefreq><priority>%s</priority></url>"
                   % (LIVE, _loc, _today, _cf, _pri))
    _sm.append("</urlset>")
    with open(os.path.join(SITE, "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write("\n".join(_sm) + "\n")
    print("  wrote sitemap.xml (%d urls)" % len(_pages))

    print("Site ready at ./site")

if __name__ == "__main__":
    build()
