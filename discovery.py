"""One-time slug verifier.

Pings each Greenhouse/Lever/Ashby/Workday endpoint in companies.yaml and
prints whether each returned a usable response. Run this locally before
trusting the registry:

    python discovery.py

Exit code is non-zero if any company failed, so this can be wired into CI
later if desired.
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

import requests

from adapters.base import DEFAULT_HEADERS
from adapters.http_util import BrowserRequestException, browser_session
from scraper import load_registry

GH = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
LV = "https://api.lever.co/v0/postings/{slug}?mode=json"
AS = "https://api.ashbyhq.com/posting-api/job-board/{slug}"
WD = "https://{tenant}.{wd_pod}.{wd_host}/wday/cxs/{tenant}/{site}/jobs"
AMAZON_JOBS = "https://www.amazon.jobs/en/search.json"
WK = "https://apply.workable.com/api/v1/widget/accounts/{slug}"
GEM = "https://jobs.gem.com/api/public/graphql"
GEM_QUERY = """
query JobBoardList($boardId: String!) {
  oatsExternalJobPostings(boardId: $boardId) {
    jobPostings { id title }
  }
}
"""
RIP = "https://ats.rippling.com/{slug}/jobs"
SR = "https://api.smartrecruiters.com/v1/companies/{slug}/postings"
RC = "https://{slug}.recruitee.com/api/offers"
WIZ = "https://www.wiz.io/api/fetch-jobs-data"
CB = "https://www.coinbase.com/api/v2/careers"
CB_GH = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
SNYK_JOBS = "https://snyk.io/api/next/jobs"
EF = "https://{host}/api/apply/v2/jobs"
MS = "https://apply.careers.microsoft.com/api/pcsx/search"
LI = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
GOOGLE = "https://www.google.com/about/careers/applications/jobs/results/"
APPLE = "https://jobs.apple.com/en-us/search"
META_SITEMAP = "https://www.metacareers.com/jobs/sitemap.xml"
META_JOBS_PAGE = "https://www.metacareers.com/jobs"
UBER_ORACLE = (
    "https://iaziqy.fa.ocs.oraclecloud.com/hcmRestApi/resources/latest/"
    "recruitingCEJobRequisitions"
)
OPTIVER_JOBS = "https://www.optiver.com/en/api/v1/jobs"
TWO_SIGMA_FEED = "https://careers.twosigma.com/careers/OpenRoles/feed/"
DESHAW_CAREERS = "https://www.deshaw.com/careers/"


def _check_get(url: str) -> tuple[int, int]:
    try:
        r = requests.get(url, headers=DEFAULT_HEADERS, timeout=15)
        count = 0
        if r.ok:
            try:
                payload = r.json()
                if isinstance(payload, dict):
                    count = len(payload.get("jobs") or [])
                elif isinstance(payload, list):
                    count = len(payload)
            except ValueError:
                count = -1
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_workable(slug: str) -> tuple[int, int]:
    return _check_get(WK.format(slug=slug))


def _check_jibe(company: dict[str, Any]) -> tuple[int, int]:
    host = company["careers_host"]
    url = f"https://{host}/api/jobs"
    try:
        r = requests.get(
            url, params={"page": 1, "limit": 1}, headers=DEFAULT_HEADERS, timeout=15
        )
        count = 0
        if r.ok:
            try:
                count = (r.json().get("totalCount") or 0)
            except ValueError:
                count = -1
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_gem(slug: str) -> tuple[int, int]:
    headers = {
        **DEFAULT_HEADERS,
        "Content-Type": "application/json",
        "Origin": "https://jobs.gem.com",
        "Referer": f"https://jobs.gem.com/{slug}",
    }
    try:
        r = requests.post(
            GEM,
            json={
                "operationName": "JobBoardList",
                "query": GEM_QUERY,
                "variables": {"boardId": slug},
            },
            headers=headers,
            timeout=15,
        )
        count = 0
        if r.ok:
            try:
                payload = r.json()
                postings = (
                    payload.get("data", {})
                    .get("oatsExternalJobPostings", {})
                    .get("jobPostings")
                    or []
                )
                count = len(postings)
            except ValueError:
                count = -1
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_rippling(slug: str) -> tuple[int, int]:
    try:
        r = requests.get(
            RIP.format(slug=slug), headers=DEFAULT_HEADERS, timeout=15
        )
        count = 0
        if r.ok:
            match = re.search(
                r'<script id="__NEXT_DATA__" type="application/json">(.+?)</script>',
                r.text,
                re.DOTALL,
            )
            if match:
                payload = json.loads(match.group(1))
                jobs = payload.get("props", {}).get("pageProps", {}).get("jobs") or {}
                if isinstance(jobs, dict):
                    count = jobs.get("totalItems") or len(jobs.get("items") or [])
                elif isinstance(jobs, list):
                    count = len(jobs)
        return r.status_code, count
    except (requests.RequestException, ValueError):
        return 0, 0


def _check_uber() -> tuple[int, int]:
    # Uber migrated off www.uber.com's old loadSearchJobsResults API onto
    # Oracle Recruiting Cloud (see adapters/uber.py) - this checks the same
    # stateless GET the production adapter uses.
    finder = "findReqs;siteNumber=CX_1,limit=1,offset=0,sortBy=POSTING_DATES_DESC"
    url = (
        f"{UBER_ORACLE}?onlyData=true"
        "&expand=requisitionList.secondaryLocations"
        f"&finder={finder}"
    )
    try:
        r = requests.get(
            url,
            headers={**DEFAULT_HEADERS, "Accept": "application/json"},
            timeout=15,
        )
        count = 0
        if r.ok:
            try:
                items = r.json().get("items") or []
                if items:
                    count = items[0].get("TotalJobsCount") or 0
            except ValueError:
                count = -1
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_smartrecruiters(slug: str) -> tuple[int, int]:
    try:
        r = requests.get(
            SR.format(slug=slug),
            params={"offset": 0, "limit": 1},
            headers=DEFAULT_HEADERS,
            timeout=15,
        )
        count = 0
        if r.ok:
            try:
                count = r.json().get("totalFound") or 0
            except ValueError:
                count = -1
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_eightfold(company: dict[str, Any]) -> tuple[int, int]:
    host = company.get("careers_host") or "explore.jobs.netflix.net"
    domain = company.get("domain") or company.get("slug") or "netflix.com"
    try:
        r = requests.get(
            EF.format(host=host),
            params={"domain": domain, "batch": 0, "limit": 10},
            headers=DEFAULT_HEADERS,
            timeout=15,
        )
        count = 0
        if r.ok:
            try:
                payload = r.json()
                count = payload.get("count") or len(payload.get("positions") or [])
            except ValueError:
                count = -1
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_microsoft(company: dict[str, Any]) -> tuple[int, int]:
    domain = company.get("domain") or company.get("slug") or "microsoft.com"
    try:
        r = requests.get(
            MS,
            params={"domain": domain, "query": "", "location": "", "start": 0, "count": 10},
            headers=DEFAULT_HEADERS,
            timeout=15,
        )
        count = 0
        if r.ok:
            try:
                payload = r.json()
                data = payload.get("data")
                if isinstance(data, dict):
                    count = data.get("count") or len(data.get("positions") or [])
                elif isinstance(data, list):
                    count = len(data)
            except ValueError:
                count = -1
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_google_careers() -> tuple[int, int]:
    try:
        r = requests.get(
            GOOGLE,
            params={"page": 1},
            headers={**DEFAULT_HEADERS, "Accept": "text/html,application/json,*/*"},
            timeout=15,
        )
        count = 0
        if r.ok:
            match = re.search(
                r"AF_initDataCallback\(\{key:\s*'ds:1',\s*hash:\s*'\d+',\s*data:(.*?),\s*sideChannel:",
                r.text,
                re.DOTALL,
            )
            if match:
                try:
                    data = json.loads(match.group(1))
                    count = len(data[0]) if data and data[0] else 0
                except ValueError:
                    count = -1
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_apple() -> tuple[int, int]:
    try:
        r = requests.get(
            APPLE,
            params={"sort": "newest", "page": 1},
            headers={
                **DEFAULT_HEADERS,
                "Accept": "text/html,application/json,*/*",
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                ),
            },
            timeout=15,
        )
        count = 0
        if r.ok:
            count = len(set(re.findall(r'href="/en-us/details/(\d+)/', r.text)))
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_amazon_jobs(company: dict[str, Any]) -> tuple[int, int]:
    base_query = str(
        company.get("amazon_query") or company.get("base_query") or ""
    ).strip()
    try:
        params: dict[str, Any] = {"offset": 0, "result_limit": 10}
        if base_query:
            params["base_query"] = base_query
        r = requests.get(
            AMAZON_JOBS,
            params=params,
            headers={**DEFAULT_HEADERS, "Accept": "application/json"},
            timeout=15,
        )
        count = len(r.json().get("jobs") or []) if r.ok else 0
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_meta() -> tuple[int, int]:
    # The Facebook edge 400s any request missing a full browser client-hint
    # set (and DEFAULT_HEADERS' bot-flavored UA/Accept trip that filter) -
    # mirror adapters/meta.py's _browser_headers()/_new_session() exactly,
    # including the cookie-warming GET, rather than merging DEFAULT_HEADERS.
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
        ),
        "Accept": (
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "image/avif,image/webp,image/apng,*/*;q=0.8"
        ),
        "Accept-Language": "en-US,en;q=0.9",
        "sec-ch-ua": (
            '"Chromium";v="140", "Not=A?Brand";v="24", "Google Chrome";v="140"'
        ),
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    }
    try:
        session = requests.Session()
        session.headers.clear()
        session.headers.update(headers)
        try:
            session.get(META_JOBS_PAGE, timeout=15)
        except requests.RequestException:
            pass
        r = session.get(META_SITEMAP, timeout=15)
        count = 0
        if r.ok:
            count = r.text.count("<loc>https://www.metacareers.com/profile/job_details/")
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_wiz() -> tuple[int, int]:
    try:
        r = requests.get(WIZ, headers=DEFAULT_HEADERS, timeout=15)
        count = 0
        if r.ok:
            payload = r.json()
            if isinstance(payload, dict):
                count = len(payload.get("allJobPostings") or [])
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_coinbase(company: dict[str, Any]) -> tuple[int, int]:
    slug = company.get("greenhouse_slug") or company.get("slug") or "cdpjobs"
    headers = {
        **DEFAULT_HEADERS,
        "Accept": "application/json",
        "CB-CLIENT": "CoinbaseWeb",
        "cb-version": "2021-01-11",
        "Referer": "https://www.coinbase.com/careers/positions",
    }
    try:
        r = requests.get(CB, headers=headers, timeout=15)
        if r.ok:
            payload = r.json()
            departments = (payload.get("data") or {}).get("departments") or []
            count = sum(len(d.get("jobs") or []) for d in departments if isinstance(d, dict))
            if count:
                return r.status_code, count
        gh = requests.get(
            CB_GH.format(slug=slug),
            headers=headers,
            timeout=15,
        )
        if gh.ok:
            return gh.status_code, len(gh.json().get("jobs") or [])
        return r.status_code, 0
    except requests.RequestException:
        return 0, 0


def _check_snyk() -> tuple[int, int]:
    try:
        r = requests.get(
            SNYK_JOBS,
            headers={
                **DEFAULT_HEADERS,
                "Accept": "application/json",
                "Referer": "https://snyk.io/careers/all-jobs/",
            },
            timeout=15,
        )
        count = 0
        if r.ok:
            try:
                body = r.json()
                if body.get("success"):
                    count = len(body.get("data") or [])
            except ValueError:
                count = -1
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_optiver() -> tuple[int, int]:
    try:
        r = requests.get(
            OPTIVER_JOBS,
            params={"from": 0},
            headers={**DEFAULT_HEADERS, "Accept": "application/json"},
            timeout=15,
        )
        count = 0
        if r.ok:
            try:
                payload = r.json()
                count = payload.get("totalCount") or len(payload.get("items") or [])
            except ValueError:
                count = -1
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_two_sigma() -> tuple[int, int]:
    try:
        r = requests.get(TWO_SIGMA_FEED, headers=DEFAULT_HEADERS, timeout=15)
        count = 0
        if r.ok:
            count = r.text.count("<item>")
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_deshaw() -> tuple[int, int]:
    try:
        r = requests.get(
            DESHAW_CAREERS,
            headers={
                **DEFAULT_HEADERS,
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                ),
            },
            timeout=15,
        )
        count = 0
        if r.ok:
            match = re.search(
                r'<script id="__NEXT_DATA__" type="application/json">(.+?)</script>',
                r.text,
                re.DOTALL,
            )
            if match:
                try:
                    payload = json.loads(match.group(1))
                    props = payload.get("props", {}).get("pageProps", {})
                    count = len(props.get("regularJobs") or [])
                except ValueError:
                    count = -1
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _check_linkedin(company: dict[str, Any]) -> tuple[int, int]:
    company_id = company.get("linkedin_company_id") or "1337"
    location = company.get("search_location") or "United States"
    try:
        r = requests.get(
            LI,
            params={"f_C": company_id, "location": location, "start": 0},
            headers={
                **DEFAULT_HEADERS,
                "Accept": "text/html,application/json,*/*",
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                ),
            },
            timeout=15,
        )
        count = 0
        if r.ok:
            count = len(re.findall(r'data-entity-urn="urn:li:jobPosting:(\d+)"', r.text))
        return r.status_code, count
    except requests.RequestException:
        return 0, 0


def _workday_jobs_url(company: dict[str, Any]) -> str:
    tenant = company["tenant"]
    site = company["site"]
    cxs_host = (company.get("workday_cxs_host") or "").strip()
    if cxs_host:
        return f"https://{cxs_host}/wday/cxs/{tenant}/{site}/jobs"
    wd_pod = company.get("wd_pod") or "wd5"
    wd_host = company.get("workday_wd_host") or "myworkdayjobs.com"
    return WD.format(tenant=tenant, wd_pod=wd_pod, site=site, wd_host=wd_host)


def _check_workday(company: dict[str, Any]) -> tuple[int, int]:
    url = _workday_jobs_url(company)
    try:
        with browser_session({"Content-Type": "application/json"}) as session:
            r = session.post(
                url,
                json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""},
                timeout=15,
            )
        count = 0
        if r.ok:
            try:
                count = (r.json().get("total") or 0)
            except ValueError:
                count = -1
        return r.status_code, count
    except BrowserRequestException:
        return 0, 0


def main() -> int:
    companies = load_registry()
    ok = 0
    bad: list[str] = []
    skipped = 0

    print(f"{'Company':35} {'ATS':12} {'Status':8} {'Count'}")
    print("-" * 70)

    for company in companies:
        name = company["name"]
        ats = company["ats"]

        if ats == "tier3_todo":
            print(f"{name:35} {ats:12} SKIP")
            skipped += 1
            continue

        if ats == "greenhouse":
            status, count = _check_get(GH.format(slug=company["slug"]))
        elif ats == "lever":
            status, count = _check_get(LV.format(slug=company["slug"]))
        elif ats == "ashby":
            status, count = _check_get(AS.format(slug=company["slug"]))
        elif ats == "workday":
            status, count = _check_workday(company)
        elif ats == "workable":
            status, count = _check_workable(company["slug"])
        elif ats == "jibe":
            status, count = _check_jibe(company)
        elif ats == "rippling":
            status, count = _check_rippling(company["slug"])
        elif ats == "gem":
            status, count = _check_gem(company["slug"])
        elif ats == "uber":
            status, count = _check_uber()
        elif ats == "smartrecruiters":
            status, count = _check_smartrecruiters(company["slug"])
        elif ats == "eightfold":
            status, count = _check_eightfold(company)
        elif ats == "google_careers":
            status, count = _check_google_careers()
        elif ats == "microsoft":
            status, count = _check_microsoft(company)
        elif ats == "apple":
            status, count = _check_apple()
        elif ats == "amazon_jobs":
            status, count = _check_amazon_jobs(company)
        elif ats == "meta":
            status, count = _check_meta()
        elif ats == "linkedin":
            status, count = _check_linkedin(company)
        elif ats == "recruitee":
            status, count = _check_get(RC.format(slug=company["slug"]))
        elif ats == "wiz":
            status, count = _check_wiz()
        elif ats == "coinbase":
            status, count = _check_coinbase(company)
        elif ats == "snyk":
            status, count = _check_snyk()
        elif ats == "optiver":
            status, count = _check_optiver()
        elif ats == "two_sigma":
            status, count = _check_two_sigma()
        elif ats == "deshaw":
            status, count = _check_deshaw()
        else:
            print(f"{name:35} {ats:12} UNKNOWN")
            bad.append(name)
            continue

        flag = "OK " if 200 <= status < 300 else "BAD"
        print(f"{name:35} {ats:12} {status:<5} {flag} {count}")
        if 200 <= status < 300:
            ok += 1
        else:
            bad.append(name)

    print("-" * 70)
    print(f"OK: {ok}   BAD: {len(bad)}   tier3-skipped: {skipped}")
    if bad:
        print("\nBroken slugs to fix in companies.yaml:")
        for n in bad:
            print(f"  - {n}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
