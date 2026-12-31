"""One-off fare scan: a fixed set of dates for one route, saved to data/scans/<name>.json.

For questions like "when is Japan cheapest in 2027 for 2-3 weeks?" without adding a tracked route.
Each date × stay is one search, so the number of searches is printed before anything runs.
    SERPAPI_KEY=... python scan.py --name japan-2027 --from AMS --to NRT,HND,KIX \\
        --dates 2027-01-13,2027-02-10 --nights 14,21 --cabin economy
    python scan.py ... --monthly 2027-01:2027-12 --weekday 2   # one departure per month, on a Wednesday
"""
import argparse
import json
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from flights.providers import CABINS, DemoProvider, Query, SerpApiProvider

ROOT = Path(__file__).parent
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("scan")


def monthly_dates(span: str, weekday: int, day: int = 10) -> list[date]:
    """The first `weekday` on or after `day` of every month in 'YYYY-MM:YYYY-MM'."""
    start, end = (date.fromisoformat(p + "-01") for p in span.split(":"))
    out, m = [], start
    while m <= end:
        d = m.replace(day=day)
        out.append(d + timedelta(days=(weekday - d.weekday()) % 7))
        m = (m.replace(day=28) + timedelta(days=4)).replace(day=1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--from", dest="origin", required=True)
    ap.add_argument("--to", required=True)
    ap.add_argument("--dates", default="", help="comma-separated departure dates")
    ap.add_argument("--monthly", default="", help="YYYY-MM:YYYY-MM, one departure per month")
    ap.add_argument("--weekday", type=int, default=2, help="for --monthly: Monday = 0")
    ap.add_argument("--nights", default="14", help="comma-separated stay lengths")
    ap.add_argument("--cabin", default="economy", choices=CABINS)
    ap.add_argument("--adults", type=int, default=1)
    ap.add_argument("--max-searches", type=int, default=40)
    ap.add_argument("--demo", action="store_true")
    a = ap.parse_args()
    if not re.fullmatch(r"[a-z0-9-]{1,40}", a.name):
        log.error("--name: lowercase letters, digits and dashes")
        return 1

    today = datetime.now(timezone.utc).date()
    dates = [date.fromisoformat(d) for d in a.dates.split(",") if d] + (monthly_dates(a.monthly, a.weekday) if a.monthly else [])
    dates = sorted({d for d in dates if d > today})
    nights = [int(n) for n in a.nights.split(",") if n]
    trips = [(d, n) for d in dates for n in nights]
    log.info("%d searches: %d dates × %d stays", len(trips), len(dates), len(nights))
    if len(trips) > a.max_searches:
        log.error("More than --max-searches (%d). Pick fewer dates or stays.", a.max_searches)
        return 1

    key = os.environ.get("SERPAPI_KEY", "").strip()
    if not a.demo and not key:
        log.error("SERPAPI_KEY is not set (or use --demo for made-up prices).")
        return 1
    provider = DemoProvider(today) if a.demo else SerpApiProvider(key)
    path = ROOT / "data" / "scans" / f"{a.name}.json"
    scan = json.loads(path.read_text()) if path.exists() else {}
    scan |= {"name": a.name, "from": a.origin.upper(), "to": a.to.upper(), "cabin": a.cabin, "adults": a.adults,
             "source": provider.name, "demo": provider.demo, "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    results = {r["key"]: r for r in scan.get("results", [])}
    for d, n in trips:
        q = Query("scan", a.origin.upper(), a.to.upper(), a.cabin, d, d + timedelta(days=n), a.adults, key=f"{d}+{n}")
        row = provider.search(q)
        if row.get("fatal"):
            log.error("%s. Stopping.", row["detail"])
            break
        results[q.key] = {"key": q.key, "depart": d.isoformat(), "return": (d + timedelta(days=n)).isoformat(), "nights": n,
                          "checked": scan["updated"], **{k: row.get(k) for k in ("status", "detail", "price", "airlines", "stops", "duration", "layovers", "level", "typical", "url")}}
        log.info("  %s +%2d nights: %s", d, n, row.get("price") or row.get("detail"))
    scan["results"] = sorted(results.values(), key=lambda r: r["key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(scan, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    ok = sorted((r for r in scan["results"] if r.get("price")), key=lambda r: r["price"])
    lines = [f"## {scan['from']} → {scan['to']} · {a.cabin}", "", "| Depart | Return | Nights | Price | Airline | Stops |", "|---|---|---|---|---|---|"]
    lines += [f"| {r['depart']} | {r['return']} | {r['nights']} | {r['price']} | {', '.join(r.get('airlines') or [])} | {r.get('stops')} |" for r in ok[:15]]
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        Path(summary).write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0 if ok or not trips else 1


if __name__ == "__main__":
    raise SystemExit(main())
