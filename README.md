# ConferenceWatcher

**[Live site →](https://jwwildebeast.github.io/ConferenceWatcher/)**

![Calendar view showing upcoming conference deadlines](assets/calendar-screenshot.png)

Automatically tracks conference submission deadlines across industrial &
systems engineering, computer science, and AI — scored by reputation,
refreshed on a schedule, with every change recorded. Published as a static
site with subscribable `.ics` calendar feeds.

## How it works

- **Data sources**
  - [`huggingface/ai-deadlines`](https://github.com/huggingface/ai-deadlines) — actively-maintained, community-curated CS/AI conference deadlines, with CORE/CCF rank and h-index already attached per conference.
  - [ACM Upcoming Submission Deadlines](https://www.acm.org/conferences/upcoming-submission-deadlines) — ACM calendar entries for CFP deadlines (parsed as date-level "paper/submission" deadlines). If ACM blocks a run, the pipeline falls back to the last successful snapshot in `data/acm_deadlines_cache.json`.
  - [EasyChair Smart CFP](https://easychair.org/cfp) — conference CFP listings with submission deadlines, conference locations, start dates, and topics. If EasyChair blocks a run, the pipeline falls back to `data/easychair_deadlines_cache.json`.
  - `data/seed_conferences.yml` — hand-curated industrial/systems engineering & OR conferences (IISE, MARCON, INFORMS, WSC, POMS, IEEE CASE) that no aggregator covers. Their deadlines are entered by hand; `scrape_seed.py` just flags when a conference's page text has changed so you know to go check it.
- **Topic tracking**: `data/topic_map.yml` maps plain-English topics (from `topics_domains_fields.txt`) to the underlying tag vocabulary, so you track "machine learning" or "industrial and systems engineering" instead of memorizing acronyms. You can also track specific conferences by name directly in `watchlist.yml`.
- **Multiple deadlines per conference**: each conference-year record carries a list of typed deadlines (abstract, paper/submission, notification, registration, camera-ready, rebuttal windows, etc.), not just one. The list view shows the nearest upcoming one with the rest expandable below it; the calendar shows every one, dimming any that have already passed.
- **Concluded editions are pruned automatically**: every merge drops a conference-year record once its event end date (or, if that's unknown, its last deadline) is more than a couple of days in the past (`common.is_concluded`). Upstream aggregator files keep old years' entries alongside the current one, so without this the dataset — and the calendar — would accumulate stale, already-finished editions forever.
- **Reputation score (0-100)**: computed from CORE/CCF rank + h-index for aggregator conferences; a transparent manually-curated base score (+ small years-running bonus) for seed conferences. Every score keeps a `signals` breakdown in `data/conferences.json` — never a black box.
- **Change tracking**: every pipeline run diffs the new dataset against the previous one and appends structured entries to `data/changelog.jsonl` (deadline moved, conference added/removed, score changed). Git history is a second, full audit trail on top of that.
- **Automation**: `.github/workflows/update.yml` runs the pipeline daily (and on manual trigger), commits any changes, and — once GitHub Pages is enabled — that push republishes the site automatically.

## Repo layout

```
data/conferences.json        canonical merged + scored dataset (source of truth)
data/seed_conferences.yml    curated IE/OR/simulation conferences + manual scores
data/topic_map.yml           topic -> tag/seed_id mapping
data/changelog.jsonl         append-only structured change log
data/acm_deadlines_cache.json last successful ACM deadline snapshot (fallback cache)
data/easychair_deadlines_cache.json last successful EasyChair CFP snapshot (fallback cache)
watchlist.yml                your topics + specific conferences to track
scripts/pipeline.py          run the whole thing: fetch -> merge -> score -> diff -> write
docs/                        GitHub Pages site root (index.html, calendar-*.ics, conferences.json)
```

## Running locally

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python scripts/pipeline.py
python -m http.server 8000 --directory docs   # then open http://localhost:8000
```

## Adjusting what you track

- **Add/remove a topic or widen one**: edit `data/topic_map.yml`.
- **Add a conference not covered by the aggregator**: add an entry to `data/seed_conferences.yml`, including your own `manual_base_score` and a one-line `score_rationale`.
- **Change your personal calendar feed**: edit `watchlist.yml` (topics and/or conference name substrings) — `docs/calendar-watchlist.ics` picks it up on the next pipeline run.

## One-time setup to publish

1. Create a GitHub repo and push this project to it.
2. In the repo's Settings → Pages, set the source to the `main` branch, `/docs` folder.
3. Your site will be at `https://<user>.github.io/<repo>/`, and the feeds are subscribable via `webcal://<user>.github.io/<repo>/calendar-watchlist.ics` (Google Calendar: "Other calendars" → "From URL"; Outlook: "Add calendar" → "Subscribe from web").
