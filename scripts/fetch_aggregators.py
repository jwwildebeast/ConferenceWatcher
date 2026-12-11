"""Pull conference/deadline data from external conference deadline aggregators.

Sources:
  - huggingface/ai-deadlines YAML conference files
  - ACM Upcoming Submission Deadlines calendar page
"""
import html
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

import requests
import yaml
from bs4 import BeautifulSoup

from common import load_json, normalize_tag, parse_when, save_json

TREE_API = "https://api.github.com/repos/huggingface/ai-deadlines/git/trees/main?recursive=1"
RAW_BASE = "https://raw.githubusercontent.com/huggingface/ai-deadlines/main/"
DATA_PREFIX = "src/data/conferences/"
AI_DEADLINES_SOURCE = "ai-deadlines"
ACM_SOURCE = "acm-upcoming-submission-deadlines"
ACM_CALENDAR_URL = "https://www.acm.org/conferences/upcoming-submission-deadlines/upcoming-submission-deadlines"
ACM_DEADLINE_MONTHS_AHEAD = 12
ACM_CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "acm_deadlines_cache.json"
EASYCHAIR_SOURCE = "easychair-smart-cfp"
EASYCHAIR_CFP_URL = "https://easychair.org/cfp"
EASYCHAIR_CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "easychair_deadlines_cache.json"

HEADERS = {"User-Agent": "ConferenceWatcher/1.0 (+https://github.com/)"}
MONTH_LOOKUP = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}

_ACM_HEADING_RE = re.compile(
    r"Upcoming Submission Deadlines \| (?P<month>[A-Za-z]+),\s*(?P<year>\d{4})",
    re.IGNORECASE,
)
_ACM_DAY_RE = re.compile(
    r'<li class="day(?P<classes>[^"]*)">(?P<body>.*?)</li>',
    re.DOTALL | re.IGNORECASE,
)
_ACM_DAY_NUMBER_RE = re.compile(
    r'<div class="date">\s*(?P<day>\d{1,2})\s*</div>',
    re.IGNORECASE,
)
_ACM_INTRAMONTH_RE = re.compile(
    r'<div class="intra-month-header">\s*(?P<month>[A-Za-z]+)\s*</div>',
    re.IGNORECASE,
)
_ACM_EVENT_RE = re.compile(
    r'<div[^>]*class="event-time"[^>]*>\s*(?P<event_time>.*?)\s*</div>\s*'
    r'<div[^>]*class="event-desc"[^>]*>\s*<a(?P<attrs>[^>]*)>(?P<link_text>.*?)</a>\s*</div>',
    re.DOTALL | re.IGNORECASE,
)
_HREF_RE = re.compile(r'href="(?P<href>[^"]+)"', re.IGNORECASE)
_TITLE_RE = re.compile(r'title="(?P<title>[^"]+)"', re.IGNORECASE)
_ACM_SHORT_TITLE_RE = re.compile(r"^(?P<title>.+?)\s*'\d{2}\b")
_ACM_YEAR2_RE = re.compile(r"'(?P<year2>\d{2})\b")
_YEAR4_RE = re.compile(r"\b(?P<year4>20\d{2})\b")


def list_conference_files() -> list[str]:
    resp = requests.get(TREE_API, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    tree = resp.json().get("tree", [])
    return [
        t["path"]
        for t in tree
        if t["path"].startswith(DATA_PREFIX) and t["path"].endswith(".yml")
    ]


def fetch_raw_yaml(path: str):
    resp = requests.get(RAW_BASE + path, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return yaml.safe_load(resp.text) or []


def _parse_rankings(rankings_raw: str | None) -> dict:
    """'CCF: A, CORE: A*, THCPL: A' -> {'ccf': 'A', 'core': 'A*', 'thcpl': 'A'}"""
    out = {}
    if not rankings_raw:
        return out
    for part in rankings_raw.split(","):
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        out[k.strip().lower()] = v.strip()
    return out


def _normalize_deadlines(entry: dict) -> list[dict]:
    deadlines = []
    for d in entry.get("deadlines") or []:
        when = parse_when(d.get("date"), d.get("timezone"))
        if when is None:
            continue
        deadlines.append(
            {
                "type": d.get("type") or "deadline",
                "label": d.get("label"),
                "when": when,
                "timezone_source": d.get("timezone"),
            }
        )
    # Legacy flat-field fallback, in case any file still uses the older shape.
    if not deadlines:
        for field, dtype in (("abstract_deadline", "abstract"), ("deadline", "paper")):
            when = parse_when(entry.get(field), entry.get("timezone"))
            if when:
                deadlines.append(
                    {"type": dtype, "label": None, "when": when, "timezone_source": entry.get("timezone")}
                )
    deadlines.sort(key=lambda d: d["when"])
    return deadlines


def normalize_entry(entry: dict) -> dict | None:
    year = entry.get("year")
    title = entry.get("title")
    if not title or not year:
        return None
    place = entry.get("place") or ", ".join(
        p for p in (entry.get("city"), entry.get("country")) if p
    ) or entry.get("venue")

    return {
        "id": entry.get("id") or f"{normalize_tag(title)}{year}",
        "title": title,
        "full_name": entry.get("full_name"),
        "year": year,
        "link": entry.get("link"),
        "place": place,
        "date": {
            "start": str(entry.get("start")) if entry.get("start") else None,
            "end": str(entry.get("end")) if entry.get("end") else None,
        },
        "deadlines": _normalize_deadlines(entry),
        "tags": sorted({normalize_tag(t) for t in (entry.get("tags") or [])}),
        "sources": [AI_DEADLINES_SOURCE],
        "basis": "computed",
        "rankings": _parse_rankings(entry.get("rankings")),
        "hindex": entry.get("hindex"),
        "note": entry.get("note"),
    }


def _month_starts(start: date, months: int) -> list[date]:
    cur = date(start.year, start.month, 1)
    out = []
    for _ in range(months):
        out.append(cur)
        if cur.month == 12:
            cur = date(cur.year + 1, 1, 1)
        else:
            cur = date(cur.year, cur.month + 1, 1)
    return out


def _acm_request_month(start: date) -> str:
    params = {
        "startDate0": start.strftime("%Y%m%d"),
        "eventType0": "CallsForPapers",
        "view0": "month",
    }
    resp = requests.get(ACM_CALENDAR_URL, params=params, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.text


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "conference"


def _normalize_name_for_match(name: str | None) -> str:
    if not name:
        return ""
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def _parse_acm_conference_year(event_time: str, link_title: str, fallback_year: int) -> int:
    m = _ACM_YEAR2_RE.search(event_time)
    if m:
        return 2000 + int(m.group("year2"))
    for text in (link_title, event_time):
        m = _YEAR4_RE.search(text)
        if m:
            return int(m.group("year4"))
    return fallback_year


def _sanitize_link(raw_href: str | None) -> str | None:
    if not raw_href:
        return None
    href = html.unescape(raw_href).strip()
    if not href.startswith("http"):
        return None
    if "not active yet" in href.lower():
        return href.split(" (", 1)[0].strip()
    if "under construction" in href.lower():
        return None
    return href


def _parse_acm_month_html(page_html: str) -> list[dict]:
    heading = _ACM_HEADING_RE.search(page_html)
    if not heading:
        return []

    month_name = heading.group("month").strip().lower()
    base_month = MONTH_LOOKUP.get(month_name)
    if base_month is None:
        return []
    base_year = int(heading.group("year"))

    records = []
    for day_match in _ACM_DAY_RE.finditer(page_html):
        classes = day_match.group("classes") or ""
        body = day_match.group("body") or ""
        day_m = _ACM_DAY_NUMBER_RE.search(body)
        if not day_m:
            continue
        day = int(day_m.group("day"))

        month = base_month
        year = base_year
        if "other-month" in classes:
            override_m = _ACM_INTRAMONTH_RE.search(body)
            if override_m:
                override_month = MONTH_LOOKUP.get(override_m.group("month").strip().lower())
                if override_month:
                    month = override_month
                    year = base_year + 1 if override_month < base_month else base_year
            else:
                month = 12 if base_month == 1 else base_month - 1
                year = base_year - 1 if base_month == 1 else base_year

        try:
            deadline_date = date(year, month, day)
        except ValueError:
            continue

        for event_m in _ACM_EVENT_RE.finditer(body):
            event_time_raw = html.unescape(re.sub(r"\s+", " ", event_m.group("event_time"))).strip()
            attrs = event_m.group("attrs") or ""
            link_text = html.unescape(re.sub(r"\s+", " ", event_m.group("link_text") or "")).strip()

            title_attr_m = _TITLE_RE.search(attrs)
            link_title = html.unescape(title_attr_m.group("title")).strip() if title_attr_m else link_text
            href_m = _HREF_RE.search(attrs)
            link = _sanitize_link(href_m.group("href") if href_m else None)

            short_title_m = _ACM_SHORT_TITLE_RE.match(event_time_raw)
            short_title = short_title_m.group("title").strip() if short_title_m else link_title
            conf_year = _parse_acm_conference_year(event_time_raw, link_title, deadline_date.year)
            deadline_when = datetime(
                deadline_date.year, deadline_date.month, deadline_date.day, 23, 59, 59, tzinfo=timezone.utc
            ).isoformat()

            records.append(
                {
                    "id": f"acm-{_slugify(short_title)}-{conf_year}",
                    "title": short_title,
                    "full_name": link_title,
                    "year": conf_year,
                    "link": link,
                    "place": None,
                    "date": {"start": None, "end": None},
                    "deadlines": [
                        {
                            "type": "paper",
                            "label": "submission deadline (ACM calendar)",
                            "when": deadline_when,
                            "timezone_source": "UTC",
                        }
                    ],
                    "tags": ["computer-science"],
                    "sources": [ACM_SOURCE],
                    "basis": "computed",
                    "rankings": {},
                    "hindex": None,
                    "note": f"From ACM Upcoming Submission Deadlines calendar ({deadline_date.isoformat()}).",
                }
            )
    return records


def fetch_acm_deadlines(months_ahead: int = ACM_DEADLINE_MONTHS_AHEAD) -> list[dict]:
    months = _month_starts(date.today(), months_ahead)
    dedup = {}
    for month_start in months:
        html_text = _acm_request_month(month_start)
        for record in _parse_acm_month_html(html_text):
            deadline_key = tuple((d["type"], d["when"]) for d in (record.get("deadlines") or []))
            key = (record["id"], deadline_key)
            dedup[key] = record
    return list(dedup.values())


def _read_acm_cache() -> list[dict]:
    cached = load_json(ACM_CACHE_PATH, default=None)
    if isinstance(cached, dict) and isinstance(cached.get("records"), list):
        return cached["records"]
    if isinstance(cached, list):
        return cached
    return []


def _write_acm_cache(records: list[dict]) -> None:
    payload = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "records": records,
    }
    save_json(ACM_CACHE_PATH, payload)


def _parse_easychair_date(value: str | None) -> date | None:
    if not value:
        return None
    value = re.sub(r"\s+", " ", html.unescape(value)).strip()
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _parse_easychair_page(page_html: str) -> list[dict]:
    soup = BeautifulSoup(page_html, "html.parser")
    table = soup.select_one("table.ct_table[data-kind='new']")
    if table is None:
        return []

    records = []
    for row in table.select("tbody tr"):
        cells = row.find_all("td", recursive=False)
        if len(cells) < 6:
            continue

        values = [" ".join(cell.get_text(" ", strip=True).split()) for cell in cells[:6]]
        acronym = values[0].strip()
        full_name = values[1].strip()
        place = values[2].strip() or None
        deadline = _parse_easychair_date(values[3])
        start = _parse_easychair_date(values[4])
        if not acronym or not deadline:
            continue

        title_link = row.find("a", href=re.compile(r"^/cfp/[^?]+"))
        detail_path = title_link.get("href") if title_link else None
        link = f"https://easychair.org{detail_path}" if detail_path else EASYCHAIR_CFP_URL

        topic_cell = cells[5]
        tags = sorted(
            {
                normalize_tag(topic)
                for topic in (
                    " ".join(a.get_text(" ", strip=True).split()).strip()
                    for a in topic_cell.find_all("a", href=True)
                )
                if topic
            }
        )
        if not tags:
            tags = ["computer-science"]

        year = start.year if start else deadline.year
        deadline_when = datetime(
            deadline.year, deadline.month, deadline.day, 23, 59, 59, tzinfo=timezone.utc
        ).isoformat()
        records.append(
            {
                "id": f"easychair-{_slugify(acronym)}-{year}",
                "title": acronym,
                "full_name": full_name or acronym,
                "year": year,
                "link": link,
                "place": place,
                "date": {
                    "start": start.isoformat() if start else None,
                    "end": None,
                },
                "deadlines": [
                    {
                        "type": "paper",
                        "label": "submission deadline (EasyChair)",
                        "when": deadline_when,
                        "timezone_source": "UTC",
                    }
                ],
                "tags": tags,
                "sources": [EASYCHAIR_SOURCE],
                "basis": "computed",
                "rankings": {},
                "hindex": None,
                "note": f"From EasyChair Smart CFP ({deadline.isoformat()} submission deadline).",
            }
        )
    return records


def fetch_easychair_deadlines() -> list[dict]:
    resp = requests.get(EASYCHAIR_CFP_URL, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    records = _parse_easychair_page(resp.text)
    dedup = {}
    for record in records:
        deadline_key = tuple((d["type"], d["when"]) for d in record["deadlines"])
        dedup[(record["id"], deadline_key)] = record
    return list(dedup.values())


def _read_easychair_cache() -> list[dict]:
    cached = load_json(EASYCHAIR_CACHE_PATH, default=None)
    if isinstance(cached, dict) and isinstance(cached.get("records"), list):
        return cached["records"]
    if isinstance(cached, list):
        return cached
    return []


def _write_easychair_cache(records: list[dict]) -> None:
    save_json(
        EASYCHAIR_CACHE_PATH,
        {
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "records": records,
        },
    )


def fetch_all(sleep_between: float = 0.0) -> list[dict]:
    records = []
    for path in list_conference_files():
        try:
            raw_entries = fetch_raw_yaml(path)
        except (requests.RequestException, yaml.YAMLError) as exc:
            print(f"warning: failed to fetch/parse {path}: {exc}", file=sys.stderr)
            continue
        for entry in raw_entries:
            norm = normalize_entry(entry)
            if norm:
                records.append(norm)
        if sleep_between:
            time.sleep(sleep_between)

    try:
        acm_records = fetch_acm_deadlines()
        if acm_records:
            _write_acm_cache(acm_records)
    except requests.RequestException as exc:
        print(f"warning: failed to fetch ACM deadlines: {exc}", file=sys.stderr)
        acm_records = _read_acm_cache()
        if acm_records:
            print(
                f"warning: using cached ACM deadlines from {ACM_CACHE_PATH}",
                file=sys.stderr,
            )
        else:
            print("warning: ACM cache is empty/unavailable", file=sys.stderr)

    try:
        easychair_records = fetch_easychair_deadlines()
        if easychair_records:
            _write_easychair_cache(easychair_records)
    except requests.RequestException as exc:
        print(f"warning: failed to fetch EasyChair CFP: {exc}", file=sys.stderr)
        easychair_records = _read_easychair_cache()
        if easychair_records:
            print(
                f"warning: using cached EasyChair CFP deadlines from {EASYCHAIR_CACHE_PATH}",
                file=sys.stderr,
            )
        else:
            print("warning: EasyChair cache is empty/unavailable", file=sys.stderr)

    existing_name_keys_by_year = {}
    for r in records:
        year = r.get("year")
        existing_name_keys_by_year.setdefault(year, set()).update(
            {_normalize_name_for_match(r.get("title")), _normalize_name_for_match(r.get("full_name"))}
        )

    for external_records in (acm_records, easychair_records):
        for r in external_records:
            year = r.get("year")
            existing_keys = existing_name_keys_by_year.get(year, set())
            name_keys = {
                _normalize_name_for_match(r.get("title")),
                _normalize_name_for_match(r.get("full_name")),
            }
            name_keys.discard("")
            if name_keys and name_keys.intersection(existing_keys):
                continue
            records.append(r)
            existing_name_keys_by_year.setdefault(year, set()).update(name_keys)
    return records


if __name__ == "__main__":
    recs = fetch_all()
    print(f"fetched {len(recs)} conference-year records from aggregators")
