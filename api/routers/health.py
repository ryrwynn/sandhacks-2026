import time

from fastapi import APIRouter

from api import db
from contracts.api_models import HealthResponse, ListingsCheck

router = APIRouter(tags=["health"])

# The listings query is the one the whole site depends on, and the API turns its errors into empty results, so
# health runs it for real. Cached so the container healthcheck (every 30 s) doesn't rerun it each time.
LISTINGS_CHECK_TTL_S = 60
_listings_cache: dict = {"at": 0.0, "check": None}


def listings_check() -> ListingsCheck:
    c = _listings_cache
    if c["check"] is not None and time.monotonic() - c["at"] < LISTINGS_CHECK_TTL_S:
        return c["check"]
    try:
        rows = db.listing_page(limit=1)
        total = int(rows[0]["total"]) if rows else 0
        check = ListingsCheck(ok=total > 0, total=total,
                              error=None if total else "the listings query returned no listings")
    except db.DBUnavailable as e:
        check = ListingsCheck(ok=False, error=(str(e).splitlines() or ["database error"])[0][:200])
    c.update(at=time.monotonic(), check=check)
    return check


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """Always 200. status is 'degraded' when the database can't be reached, or when the listings query fails or
    returns nothing (listings_check says which)."""
    try:
        db.ping()
        info = db.health_info()
    except Exception:
        return HealthResponse(status="degraded", database=False,
                              listings_check=ListingsCheck(ok=False, error="database unavailable"))
    check = listings_check()
    return HealthResponse(status="ok" if check.ok else "degraded", database=True, listings_check=check, **info)
