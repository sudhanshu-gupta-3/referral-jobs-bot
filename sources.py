"""Job sources. Each fetcher returns a list of Job objects for one platform.

To add a platform: write a fetch_<name>() function that returns list[Job]
and register it in SOURCES at the bottom of this file.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
TIMEOUT = 30

session = requests.Session()
session.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
# Retry dropped connections / rate limits / server errors with growing waits (2s, 4s, 8s, 16s).
_retry = Retry(total=4, connect=4, read=4, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504),
               allowed_methods=None, respect_retry_after_header=False)
session.mount("https://", HTTPAdapter(max_retries=_retry))


@dataclass
class Job:
    platform: str          # key in config.yaml, e.g. "mercor"
    id: str                # stable id used to detect new posts
    title: str
    url: str               # plain public job URL
    pay: str = ""          # e.g. "$40-60/hr"
    location: str = ""     # e.g. "Remote · USA only"
    commitment: str = ""   # e.g. "part-time"
    summary: str = ""      # short plain-text description
    posted_at: str = ""    # ISO-ish string, used only for ordering
    tags: list[str] = field(default_factory=list)
    spots_left: int | None = None  # real remaining openings, when the platform says

    def search_text(self) -> str:
        return " ".join([self.title, self.summary, " ".join(self.tags)]).lower()


def _clean(text: str | None, limit: int = 0) -> str:
    """Strip markdown/HTML noise and collapse whitespace."""
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[*_#`>]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if limit and len(text) > limit:
        text = text[: limit].rsplit(" ", 1)[0].rstrip(",.;:") + "…"
    return text


def _money(lo, hi, unit: str) -> str:
    def f(v):
        v = float(v)
        return f"{v:,.0f}" if v == int(v) else f"{v:,.2f}"

    if lo and hi and float(lo) != float(hi):
        return f"${f(lo)}–{f(hi)}{unit}"
    if hi or lo:
        return f"${f(hi or lo)}{unit}"
    return ""


# --------------------------------------------------------------------------
# Mercor: public JSON used by work.mercor.com/explore
# --------------------------------------------------------------------------
def fetch_mercor() -> list[Job]:
    r = session.get("https://aws.api.mercor.com/work/listings-explore-page", timeout=TIMEOUT)
    r.raise_for_status()
    units = {"hourly": "/hr", "yearly": "/yr", "per-task": "/task", "one-time": " one-time"}
    jobs = []
    for l in r.json().get("listings", []):
        if l.get("status") != "active" or l.get("isPrivate") or l.get("disableApplications"):
            continue
        lid = l["listingId"]
        countries = l.get("eligibleResidenceLocation") or l.get("eligibleLocation") or []
        loc = l.get("location") or ""
        if countries:
            loc = f"{loc} · {', '.join(countries)} only".strip(" ·")
        pay = _money(l.get("rateMin"), l.get("rateMax"), units.get(l.get("payRateFrequency"), ""))
        if not pay and l.get("hourlyPayRate"):
            pay = _money(l["hourlyPayRate"], None, "/hr")
        jobs.append(Job(
            platform="mercor",
            id=lid,
            title=_clean(l.get("title")),
            url=f"https://work.mercor.com/jobs/{lid}",
            pay=pay,
            location=loc,
            commitment=l.get("commitment") or "",
            summary=_clean(re.sub(r"\*\*About the Role\*\*", "", l.get("description") or ""), 220),
            posted_at=l.get("postedAt") or l.get("createdAt") or "",
            tags=[l.get("listingDomain") or ""],
            spots_left=l.get("remainingSlots"),
        ))
    return jobs


# --------------------------------------------------------------------------
# micro1: public API used by micro1.ai/experts/opportunities (newest first)
# --------------------------------------------------------------------------
def fetch_micro1() -> list[Job]:
    jobs, page, limit = [], 1, 100
    while page <= 10:
        r = session.post(
            "https://prod-api.micro1.ai/api/v1/job/portal",
            params={"page": page, "limit": limit, "keyword": ""},
            json={"action": "get_all_jobs", "filters": {"type": ["EXPERT"]}},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        body = r.json()
        rows = body.get("data") or []
        for j in rows:
            rate = j.get("ideal_hourly_rate") or {}
            pay = _money(rate.get("min"), rate.get("max"), "/hr")
            if not pay:
                m = j.get("ideal_monthly_salary_min"), j.get("ideal_monthly_salary_max")
                pay = _money(*m, "/month")
            jobs.append(Job(
                platform="micro1",
                id=j["job_id"],
                title=_clean(j.get("job_name")),
                url=j.get("apply_url") or f"https://jobs.micro1.ai/post/{j['job_id']}",
                pay=pay,
                location=(j.get("location_type") or "Remote").title(),
                commitment=(j.get("engagement_type") or "").lower(),
                summary=("Skills: " + ", ".join(j.get("skills", [])[:6])) if j.get("skills") else "",
                posted_at=j.get("date_posted") or "",
                tags=[j.get("domain_slug") or "", j.get("role_type") or ""],
            ))
        if len(rows) < limit or page * limit >= int(body.get("total") or 0):
            break
        page += 1
    return jobs


# --------------------------------------------------------------------------
# Alignerr: server-rendered cards on alignerr.com/jobs?page=N
# --------------------------------------------------------------------------
def fetch_alignerr() -> list[Job]:
    jobs, seen = [], set()
    for page in range(1, 21):
        url = "https://www.alignerr.com/jobs" + (f"?page={page}" if page > 1 else "")
        r = session.get(url, timeout=TIMEOUT)
        r.raise_for_status()
        soup = BeautifulSoup(r.content, "html.parser")
        added = 0
        for a in soup.select('a[href^="/jobs/"]'):
            jid = a["href"].rsplit("/", 1)[-1]
            if jid in seen:
                continue
            seen.add(jid)
            added += 1
            parts = [p for p in a.stripped_strings if p.lower() != "apply"]
            if not parts:
                continue
            pay = next((p for p in parts if "$" in p), "")
            rest = [p for p in parts[1:] if p != pay]
            jobs.append(Job(
                platform="alignerr",
                id=jid,
                title=_clean(parts[0]),
                url=f"https://www.alignerr.com/jobs/{jid}",
                pay=pay,
                location=rest[-1] if len(rest) >= 2 else "",
                summary=_clean(rest[0], 220) if rest else "",
            ))
        if added == 0:
            break
    return jobs


# --------------------------------------------------------------------------
# Outlier: featured opportunities on outlier.ai (full list needs login)
# --------------------------------------------------------------------------
def fetch_outlier() -> list[Job]:
    r = session.get("https://outlier.ai/", timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.content, "html.parser")
    jobs, seen = [], set()
    for a in soup.select('a[href*="app.outlier.ai/opportunities/"]'):
        m = re.search(r"opportunities/(\d+)", a["href"])
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        parts = list(a.stripped_strings)
        if not parts:
            continue
        jobs.append(Job(
            platform="outlier",
            id=m.group(1),
            title=_clean(parts[0]),
            url=f"https://app.outlier.ai/opportunities/{m.group(1)}",
            pay=next((p for p in parts if "$" in p), ""),
            location="Remote",
        ))
    return jobs


# --------------------------------------------------------------------------
# Mindrift (Toloka): the roles listed on mindrift.ai/apply, one request.
# (Its Workable API rate-limits hard: ~1 day ban after a few hundred calls.)
# In-person NYC/LA studies are filtered by exclude_keywords in config.yaml.
# --------------------------------------------------------------------------
def fetch_mindrift() -> list[Job]:
    r = session.get("https://mindrift.ai/apply", timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.content, "html.parser")
    jobs, seen = [], set()
    for a in soup.select('a[href*="apply.workable.com/toloka-ai/j/"]'):
        m = re.search(r"/j/([A-Z0-9]+)", a["href"])
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        parts = [p for p in a.stripped_strings if p.lower() not in ("open", "apply")]
        if not parts:
            continue
        # pay is split over several tags: "up to $" "110" "/hr"
        rest = " ".join(parts[1:])
        pm = re.search(r"(up to\s*)?\$\s*[\d,.]+\s*(/\s*\w+)?", rest, re.I)
        pay = re.sub(r"\s+", "", pm.group(0)).replace("upto", "Up to ") if pm else ""
        jobs.append(Job(
            platform="mindrift",
            id=m.group(1),
            title=_clean(parts[0]),
            url=f"https://apply.workable.com/toloka-ai/j/{m.group(1)}/",
            pay=pay,
        ))
    return jobs

# --------------------------------------------------------------------------
# Braintrust: server-rendered cards on app.usebraintrust.com/jobs?page=N
# Freelance + full-time tech roles (software, data, design) at companies.
# --------------------------------------------------------------------------
def fetch_braintrust() -> list[Job]:
    jobs, seen = [], set()
    for page in range(1, 31):
        url = "https://app.usebraintrust.com/jobs" + (f"?page={page}" if page > 1 else "")
        r = session.get(url, timeout=TIMEOUT)
        r.raise_for_status()
        soup = BeautifulSoup(r.content, "html.parser")
        added = 0
        for a in soup.select('a[href^="/jobs/"]'):
            m = re.match(r"/jobs/(\d+)", a["href"])
            if not m or m.group(1) in seen:
                continue
            title = " ".join(a.stripped_strings)
            if not title or title.lower() == "view job":
                continue
            seen.add(m.group(1))
            added += 1
            card = a.parent.parent.parent
            parts = list(card.stripped_strings)
            i = parts.index(title) if title in parts else 0
            before, after = parts[:i], parts[i + 1:]
            if "View job" in after:
                stop = after.index("View job")
                info, skills = after[:stop], [x for x in after[stop + 1:] if x != "Expand details"]
            else:
                info, skills = after[:4], []
            pay = next((x for x in info if "$" in x), "")
            rest = [x for x in info if x != pay]
            kind = next((x for x in before if x in ("Employee", "Freelance", "Contract")), "")
            jobs.append(Job(
                platform="braintrust",
                id=m.group(1),
                title=_clean(title),
                url=f"https://app.usebraintrust.com/jobs/{m.group(1)}/",
                pay=pay,
                location=" · ".join(rest[:1]),
                commitment=" · ".join(x for x in [{"Employee": "full-time employee"}.get(kind, kind.lower()),
                                                   rest[2] if len(rest) > 2 else ""] if x),
                summary=("Skills: " + ", ".join(skills[:6])) if skills else "",
                tags=[x for x in before if x not in (kind, "New")],
            ))
        if added == 0:
            break
        time.sleep(1.5)
    return jobs


SOURCES = {
    "mercor": fetch_mercor,
    "micro1": fetch_micro1,
    "alignerr": fetch_alignerr,
    "outlier": fetch_outlier,
    "mindrift": fetch_mindrift,
    "braintrust": fetch_braintrust,
}
