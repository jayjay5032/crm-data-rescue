"""Cached acquisition of the source export.

Three source kinds, all landing in the same place as a local CSV:
  * ``local``    -- a file the client sent. Copied, never edited in place.
  * ``csv_url``  -- a direct CSV download.
  * ``socrata``  -- a paged Socrata endpoint (most US municipal open data).

Everything is cached under ``data/raw/<profile>/``. Re-running the pipeline must not
re-download; a client engagement gets re-run many times while the match rule is tuned, and
an audit that silently pulls fresh data is an audit whose numbers cannot be reproduced.
"""

from __future__ import annotations

import csv
import json
import shutil
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .schema import Profile, cache_dir

USER_AGENT = "crm-data-rescue/0.1 (+public-data demonstration)"
SOCRATA_PAGE_SIZE = 5000


class FetchError(RuntimeError):
    pass


def _http_json(url: str, timeout: int = 60) -> list[dict]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise FetchError(f"HTTP {exc.code} from {url}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise FetchError(f"could not reach {url}: {exc.reason}") from exc
    data = json.loads(payload)
    if not isinstance(data, list):
        raise FetchError(f"expected a JSON array from {url}, got {type(data).__name__}")
    return data


def _write_csv(rows: list[dict], destination: Path) -> Path:
    """Write rows to CSV with the union of all observed keys as the header.

    Socrata omits keys entirely when a value is null, so rows have ragged shapes. Taking the
    union rather than the first row's keys is the difference between a complete export and
    one missing every column that happened to be empty in row 1.
    """
    if not rows:
        raise FetchError("no rows to write; refusing to create an empty export")

    header: list[str] = []
    seen = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                header.append(key)

    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=header, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: _flatten(row.get(k, "")) for k in header})
    return destination


def _flatten(value: object) -> str:
    """Socrata returns nested objects for location columns; keep them as compact JSON."""
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"))
    return "" if value is None else str(value)


def fetch_socrata(url: str, limit: int | None, cache: Path, log=print) -> Path:
    destination = cache / "source.csv"
    rows: list[dict] = []
    offset = 0
    page_size = SOCRATA_PAGE_SIZE if limit is None else min(SOCRATA_PAGE_SIZE, limit)

    while True:
        query = {"$limit": page_size, "$offset": offset}
        paged_url = f"{url}?{urllib.parse.urlencode(query)}"
        page = _http_json(paged_url)
        rows.extend(page)
        log(f"  fetched {len(rows):,} rows")
        if len(page) < page_size:
            break
        if limit is not None and len(rows) >= limit:
            rows = rows[:limit]
            break
        offset += page_size

    return _write_csv(rows, destination)


def fetch_csv_url(url: str, cache: Path, log=print) -> Path:
    destination = cache / "source.csv"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=180) as response, destination.open("wb") as out:
            shutil.copyfileobj(response, out)
    except (urllib.error.HTTPError, urllib.error.URLError) as exc:
        raise FetchError(f"could not download {url}: {exc}") from exc
    log(f"  downloaded {destination.stat().st_size:,} bytes")
    return destination


def fetch_local(path: str, cache: Path, log=print) -> Path:
    origin = Path(path)
    if not origin.exists():
        raise FetchError(f"source.path does not exist: {origin}")
    destination = cache / "source.csv"
    shutil.copyfile(origin, destination)
    log(f"  copied {origin} ({destination.stat().st_size:,} bytes)")
    return destination


def fetch(profile: Profile, limit: int | None = None, force: bool = False, log=print) -> Path:
    cache = cache_dir(profile)
    destination = cache / "source.csv"

    if destination.exists() and not force:
        size = destination.stat().st_size
        log(f"  cache hit: {destination} ({size:,} bytes) -- use --force to re-download")
        return destination

    kind = profile.source["kind"]
    log(f"  fetching ({kind})")
    if kind == "socrata":
        result = fetch_socrata(profile.source["url"], limit, cache, log)
    elif kind == "csv_url":
        result = fetch_csv_url(profile.source["url"], cache, log)
    else:
        result = fetch_local(profile.source["path"], cache, log)

    # Record what was fetched and when. An audit report cites this.
    provenance = {
        "profile": profile.name,
        "kind": kind,
        "url": profile.source.get("url", profile.source.get("path", "")),
        "limit": limit,
        "bytes": result.stat().st_size,
        "rows": count_rows(result),
    }
    (cache / "provenance.json").write_text(
        json.dumps(provenance, indent=2), encoding="utf-8"
    )
    return result


def count_rows(path: Path) -> int:
    with path.open("r", newline="", encoding="utf-8") as handle:
        return max(0, sum(1 for _ in handle) - 1)


def read_provenance(profile: Profile) -> dict:
    path = cache_dir(profile) / "provenance.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))
