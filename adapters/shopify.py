"""Shopify careers adapter (shopify.com/careers, Ashby-backed, no public board).

List:   GET https://www.shopify.com/careers
Detail: GET https://www.shopify.com/careers?ashby_jid={id}  (redirects to the posting)

Both pages are React Router apps that inline their loader data as a
"turbo-stream" payload: one flat JSON array where objects are {"_<key index>":
<value index>} and lists hold value indexes. The careers page's loader data
lists every posting (`roles`, with display locations but no dates); the detail
page's has the description HTML and publish date.

(Until 2026-10 the list lived at /careers/search as `jobPostingsWithJobs` plus
a location-id table; that URL now redirects to /careers.)
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from typing import Any

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from adapters.description_fetch import map_descriptions_parallel
from filters import could_be_included, is_location_ambiguous, should_fetch_description
from text_util import normalize_description

from .base import DEFAULT_HEADERS, DEFAULT_TIMEOUT, AdapterError, Job

log = logging.getLogger(__name__)

CAREERS_URL = "https://www.shopify.com/careers"
POSTING_URL = "https://www.shopify.com/careers?ashby_jid={id}"
DETAIL_WORKERS = 6
# Shopify's remote regions; "Americas" postings are open to the US and
# Canada but their descriptions never say so.
REGION_LABELS = {"Americas": "Americas (Remote: United States, Canada)"}
_REMOTE_PREFIX = "Remote - "

_ENQUEUE_RE = re.compile(r"streamController\.enqueue\((\".*?\")\);", re.DOTALL)


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type(requests.RequestException),
)
def _get(url: str) -> str:
    resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=DEFAULT_TIMEOUT)
    resp.raise_for_status()
    return resp.text


def decode_turbo_stream(page_html: str) -> dict[str, Any]:
    """Decode the inlined turbo-stream payload's root value (first line)."""
    raw = "".join(json.loads(chunk) for chunk in _ENQUEUE_RE.findall(page_html))
    first_line = next((line for line in raw.split("\n") if line.strip()), "")
    if not first_line:
        return {}
    flat = json.loads(first_line)
    memo: dict[int, Any] = {}

    def resolve(i: Any) -> Any:
        # Negative indexes are sentinels (undefined, null, NaN, ...).
        if not isinstance(i, int) or i < 0 or i >= len(flat):
            return None
        if i in memo:
            return memo[i]
        value = flat[i]
        if isinstance(value, dict):
            obj: dict[str, Any] = {}
            memo[i] = obj
            for key, vi in value.items():
                obj[str(flat[int(key[1:])])] = resolve(vi)
            return obj
        if isinstance(value, list):
            items: list[Any] = []
            memo[i] = items
            items.extend(resolve(x) for x in value)
            return items
        memo[i] = value
        return value

    root = resolve(0)
    return root if isinstance(root, dict) else {}


def _route_data(root: dict[str, Any], suffix: str) -> dict[str, Any]:
    for route, data in (root.get("loaderData") or {}).items():
        if route.endswith(suffix) and isinstance(data, dict):
            return data
    return {}


def _location(role: dict[str, Any]) -> str:
    """'Remote - Ireland, United Kingdom' -> 'Remote - Ireland; Remote - United Kingdom'."""
    places: list[str] = []
    for raw in role.get("locations") or [role.get("location")]:
        text = str(raw or "").strip()
        remote = text.startswith(_REMOTE_PREFIX)
        if remote:
            text = text[len(_REMOTE_PREFIX):]
        for part in (p.strip() for p in text.split(",")):
            if part:
                places.append(
                    REGION_LABELS.get(part) or (f"{_REMOTE_PREFIX}{part}" if remote else part)
                )
    return "; ".join(dict.fromkeys(places))


def _fetch_detail(job_id: str) -> tuple[str | None, str | None] | None:
    """(description, publish date) from the posting page."""
    try:
        root = decode_turbo_stream(_get(POSTING_URL.format(id=job_id)))
    except (requests.RequestException, ValueError):
        return None
    posting = _route_data(root, "$posting").get("jobPosting") or {}
    desc = posting.get("descriptionHtml")
    return (
        normalize_description(desc, is_html=True) if desc else None,
        posting.get("publishedDate"),
    )


def fetch(company: dict[str, Any]) -> list[Job]:
    name = company.get("name", "?")
    try:
        root = decode_turbo_stream(_get(CAREERS_URL))
    except requests.HTTPError as e:
        raise AdapterError(f"Shopify HTTP {e.response.status_code} for {name}") from e
    except requests.RequestException as e:
        raise AdapterError(f"Shopify network error for {name}: {e}") from e
    except ValueError as e:
        raise AdapterError(f"Shopify careers page payload unreadable for {name}") from e

    roles = _route_data(root, "/careers").get("roles")
    if not roles:
        raise AdapterError(f"Shopify: no postings in careers page data for {name}")

    jobs: list[Job] = []
    for role in roles:
        if not isinstance(role, dict):
            continue
        job_id = str(role.get("id") or "")
        title = str(role.get("title") or "").strip()
        if not job_id or not title:
            continue
        jobs.append(
            Job(
                id=job_id,
                company=company["name"],
                title=title,
                location=_location(role),
                url=POSTING_URL.format(id=job_id),
                posted_at=None,
                department=role.get("discipline"),
                ats="shopify",
                category=company.get("category", "uncategorized"),
            )
        )

    # Most postings are remote "Americas", which only the description can
    # place in the US, so those are fetched even when the title is decisive.
    fetch_ids = [
        j.id
        for j in jobs
        if (should_fetch_description(j.title) or is_location_ambiguous(j.location))
        and could_be_included(j.title, j.location)
    ]
    details = map_descriptions_parallel(fetch_ids, _fetch_detail, max_workers=DETAIL_WORKERS)
    out: list[Job] = []
    for job in jobs:
        desc, posted_at = details.get(job.id) or (None, None)
        out.append(replace(job, description=desc, posted_at=posted_at))
    return out
