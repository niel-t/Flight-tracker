"""Flight price sources. Each provider turns one Query into one result row.

- SerpApiProvider: Google Flights results via https://serpapi.com (needs SERPAPI_KEY).
- DemoProvider: made-up but stable prices, so the dashboard can be tried without a key.
"""
import hashlib
from dataclasses import dataclass
from datetime import date
from urllib.parse import quote

import httpx

from flights.explore import DURATIONS, INTERESTS, ExploreQuery, demo_explore, parse_explore

CABINS = ["economy", "premium", "business", "first"]
CABIN_LABEL = {"economy": "economy", "premium": "premium economy", "business": "business class", "first": "first class"}
SERPAPI_CLASS = {"economy": 1, "premium": 2, "business": 3, "first": 4}


@dataclass(frozen=True)
class Query:
    route_id: str
    origin: str          # one or more IATA codes, comma-separated ("AMS,BRU")
    destination: str
    cabin: str
    depart: date
    return_: date | None  # None for one-way
    adults: int = 1
    max_stops: int | None = None
    currency: str = "EUR"
    key: str = ""         # calendar key the result is stored under (see planner.trips)
    min_layover: int | None = None  # minutes: skip connections shorter than this
    max_layover: int | None = None  # minutes: skip layovers longer than this
    no_overnight: bool = False      # skip overnight layovers
    avoid: str = ""                 # connecting airports to avoid, comma-separated
    target: float | None = None     # alert price: fares at or below it get their return layovers checked too


def google_flights_url(q: Query) -> str:
    """A Google Flights link that opens this search (used when the provider gives none)."""
    text = f"Flights from {q.origin.replace(',', ' or ')} to {q.destination.replace(',', ' or ')} on {q.depart.isoformat()}"
    text += f" returning {q.return_.isoformat()}" if q.return_ else " one way"
    text += f" {CABIN_LABEL[q.cabin]}"
    if q.adults > 1:
        text += f" {q.adults} adults"
    return f"https://www.google.com/travel/flights?q={quote(text)}&curr={q.currency}"


def serpapi_stops(max_stops: int | None) -> int:
    """SerpApi 'stops': 0 any, 1 nonstop, 2 max one stop, 3 max two stops."""
    if max_stops is None or max_stops > 2:
        return 0
    return max_stops + 1


MAX_RETURN_CHECKS = 2  # extra searches per trip, only for fares that reach the target


def layover_ok(option: dict, q: Query) -> bool:
    """Whether an itinerary's layovers fit the route's limits (Google may not apply all of them)."""
    avoid = set(filter(None, q.avoid.split(",")))
    for lay in option.get("layovers") or []:
        minutes = lay.get("duration") or 0
        if q.min_layover and minutes and minutes < q.min_layover:
            return False
        if q.max_layover and minutes > q.max_layover:
            return False
        if q.no_overnight and lay.get("overnight"):
            return False
        if lay.get("id") in avoid:
            return False
    return True


def _time(airport: dict) -> str:
    return (airport or {}).get("time", "")


def all_options(data: dict) -> list[dict]:
    """Every priced itinerary in a SerpApi google_flights response, cheapest first."""
    found = [o for o in data.get("best_flights", []) + data.get("other_flights", []) if o.get("price")]
    return sorted(found, key=lambda o: (o["price"], o.get("total_duration") or 0))


def parse_layovers(option: dict) -> list[dict]:
    return [{"id": lay.get("id", ""), "name": lay.get("name", ""), "duration": lay.get("duration"), "overnight": bool(lay.get("overnight"))}
            for lay in option.get("layovers") or []]


def parse_option(best: dict) -> dict:
    legs = best.get("flights", [])
    airlines = []
    for leg in legs:
        if leg.get("airline") and leg["airline"] not in airlines:
            airlines.append(leg["airline"])
    return {
        "price": best["price"],
        "airlines": airlines,
        "logo": best.get("airline_logo") or (legs[0].get("airline_logo") if legs else None),
        "stops": max(len(legs) - 1, 0),
        "duration": best.get("total_duration"),
        "depart_time": _time(legs[0].get("departure_airport")) if legs else "",
        "arrive_time": _time(legs[-1].get("arrival_airport")) if legs else "",
        "layovers": parse_layovers(best),
        "legs": [
            {
                "from": (leg.get("departure_airport") or {}).get("id", ""),
                "to": (leg.get("arrival_airport") or {}).get("id", ""),
                "flight": leg.get("flight_number", ""),
                "airline": leg.get("airline", ""),
            }
            for leg in legs
        ],
    }


def parse_serpapi(data: dict, q: Query, returns=None) -> dict:
    """Picks the cheapest itinerary within the layover limits from a SerpApi google_flights response.

    A cheaper itinerary outside the limits is kept apart as `over_limit`, so the dashboard can show it.
    Google's first response only has the outbound layovers. `returns(option)` looks up the return flights;
    it costs a search, so it's only used for fares that reach the target (at most MAX_RETURN_CHECKS).
    """
    url = data.get("search_metadata", {}).get("google_flights_url") or google_flights_url(q)
    found = all_options(data)
    insights = data.get("price_insights", {})
    row = {"status": "ok", "url": url, "level": insights.get("price_level"), "typical": insights.get("typical_price_range")}
    best, over, checks = None, [parse_option(o) for o in found if not layover_ok(o, q)][:1], 0
    for o in (o for o in found if layover_ok(o, q)):
        option = parse_option(o)
        if returns and q.target and o["price"] <= q.target:
            if checks == MAX_RETURN_CHECKS:
                continue
            checks += 1
            back = returns(o)
            fitting = [b for b in back or [] if layover_ok(b, q)]
            if back and not fitting:
                over.append(option | {"price": back[0]["price"], "return_layovers": parse_layovers(back[0])})
                continue
            if fitting:
                option |= {"price": fitting[0]["price"], "return_layovers": parse_layovers(fitting[0])}
            else:
                option["return_unchecked"] = True
        best = option
        break
    over = min(over, key=lambda o: o["price"], default=None)
    if over and (not best or over["price"] < best["price"]):
        row["over_limit"] = over | {"url": url}
    if not best:
        return row | {"status": "none", "detail": "No flights match the layover limits" if found else data.get("error", "No flights found")}
    return row | best


def apply_limits(row: dict, q: Query) -> dict:
    """Re-reads a stored price with the route's current limits: a trip outside them becomes `over_limit`."""
    if not row.get("price") or layover_ok(row, q) and layover_ok({"layovers": row.get("return_layovers")}, q):
        return row
    keep = {k: row[k] for k in ("url", "level", "typical", "checked", "return_date") if k in row}
    over = {k: v for k, v in row.items() if k not in ("status", "level", "typical", "checked", "return_date", "over_limit")}
    if (row.get("over_limit") or over)["price"] < over["price"]:
        over = row["over_limit"]
    return keep | {"status": "none", "detail": "No flights match the layover limits", "over_limit": over}


class SerpApiProvider:
    name = "Google Flights (SerpApi)"
    demo = False

    def __init__(self, api_key: str, client: httpx.Client | None = None):
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=60)

    def search(self, q: Query) -> dict:
        params = {
            "engine": "google_flights",
            "departure_id": q.origin,
            "arrival_id": q.destination,
            "outbound_date": q.depart.isoformat(),
            "type": 1 if q.return_ else 2,
            "travel_class": SERPAPI_CLASS[q.cabin],
            "adults": q.adults,
            "stops": serpapi_stops(q.max_stops),
            "currency": q.currency,
            "hl": "en",
            "api_key": self.api_key,
        }
        if q.return_:
            params["return_date"] = q.return_.isoformat()
        # layover lengths aren't sent: longer ones are shown separately (see parse_serpapi)
        if q.avoid:
            params["exclude_conns"] = q.avoid
        try:
            r = self.client.get("https://serpapi.com/search.json", params=params)
        except httpx.HTTPError as e:
            return {"status": "error", "detail": type(e).__name__, "url": google_flights_url(q)}
        try:
            data = r.json()
        except ValueError:
            data = {}
        fatal = fatal_error(r.status_code, data.get("error", ""))
        if fatal:
            return {"status": "error", "detail": fatal, "fatal": True, "url": google_flights_url(q)}
        if r.status_code != 200:
            return {"status": "error", "detail": data.get("error", f"HTTP {r.status_code}"), "url": google_flights_url(q)}
        limited = q.min_layover or q.max_layover or q.no_overnight or q.avoid
        return parse_serpapi(data, q, (lambda o: self._returns(params, o)) if limited and q.return_ else None)

    def _returns(self, params: dict, option: dict) -> list[dict] | None:
        """The return flights for an outbound itinerary (one search), or None if the lookup failed."""
        if not option.get("departure_token"):
            return None
        try:
            r = self.client.get("https://serpapi.com/search.json", params=params | {"departure_token": option["departure_token"]})
            return all_options(r.json()) or None if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None


    def explore(self, q: ExploreQuery) -> dict:
        """One Google Travel Explore search: the cheapest destinations from q.origin."""
        params = {
            "engine": "google_travel_explore",
            "departure_id": q.origin,
            "travel_class": SERPAPI_CLASS[q.cabin],
            "travel_duration": DURATIONS[q.duration],
            "currency": q.currency,
            "hl": "en",
            "api_key": self.api_key,
        }
        if q.month:
            params["month"] = q.month
        if q.interest:
            params["interest"] = INTERESTS[q.interest]
        try:
            r = self.client.get("https://serpapi.com/search.json", params=params)
        except httpx.HTTPError as e:
            return {"status": "error", "detail": type(e).__name__}
        try:
            data = r.json()
        except ValueError:
            data = {}
        fatal = fatal_error(r.status_code, data.get("error", ""))
        if fatal:
            return {"status": "error", "detail": fatal, "fatal": True}
        dests = parse_explore(data)
        if r.status_code != 200 or (data.get("error") and not dests):
            return {"status": "error", "detail": data.get("error", f"HTTP {r.status_code}")}
        # field names of the first raw destination, to spot API changes in the run log
        first = (data.get("destinations") or [{}])[0]
        return {"status": "ok", "destinations": dests, "raw_fields": sorted(first.keys())}


def fatal_error(status: int, message: str) -> str | None:
    """Errors that make every further search fail too: a wrong key or no searches left."""
    m = (message or "").lower()
    if status == 401 or "invalid api key" in m:
        return "SerpApi rejected the API key: check the SERPAPI_KEY repository secret"
    if status == 429 or "run out of searches" in m:
        return "No SerpApi searches left this month: upgrade the plan or lower searches_per_run"
    return None


# Rough price level per cabin relative to economy, used by the demo provider only.
DEMO_FACTOR = {"economy": 1.0, "premium": 1.7, "business": 3.8, "first": 6.5}
DEMO_AIRLINES = ["KLM", "Lufthansa", "Air France", "Emirates", "Qatar Airways", "Turkish Airlines", "SWISS", "Delta"]


class DemoProvider:
    """Made-up prices that stay the same per day, so trends and drops look realistic. Never real data."""
    name = "Demo data"
    demo = True

    def __init__(self, today: date):
        self.today = today

    def _rand(self, *parts) -> float:
        h = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
        return int.from_bytes(h[:4], "big") / 2**32

    def explore(self, q: ExploreQuery) -> dict:
        return {"status": "ok", "destinations": demo_explore(q, self.today)}

    def search(self, q: Query) -> dict:
        base = 250 + 600 * self._rand(q.origin, q.destination)
        weekday = 1.15 if q.depart.weekday() in (4, 6) else 0.95 if q.depart.weekday() in (1, 2) else 1.0
        lead = (q.depart - self.today).days
        lead_factor = 1.3 if lead < 21 else 1.0 if lead < 120 else 1.08
        noise = 0.85 + 0.3 * self._rand(q, self.today)
        trip = 1.0 if q.return_ else 0.6
        price = round(base * DEMO_FACTOR[q.cabin] * weekday * lead_factor * noise * trip * q.adults)
        stops = int(self._rand(q.cabin, q.depart) * 3)
        if q.max_stops is not None:
            stops = min(stops, q.max_stops)
        airline = DEMO_AIRLINES[int(self._rand(q.depart, q.cabin, "a") * len(DEMO_AIRLINES))]
        hubs = [h for h in ("IST", "DXB", "FRA", "CDG", "LHR", "DOH") if h not in q.avoid.split(",")]
        lo, hi = q.min_layover or 50, q.max_layover or 600
        layovers = [{"id": hubs[i % len(hubs)], "name": "", "overnight": False,
                     "duration": round(lo + (max(hi, lo) - lo) * self._rand(q, "l", i))} for i in range(stops)]
        typical = [round(base * DEMO_FACTOR[q.cabin] * trip * q.adults * f) for f in (0.95, 1.2)]
        level = "low" if price < typical[0] else "high" if price > typical[1] else "typical"
        return {
            "status": "ok",
            "price": price,
            "airlines": [airline],
            "stops": stops,
            "duration": 180 + 240 * stops + int(self._rand(q.origin, q.destination, "d") * 600),
            "depart_time": f"{q.depart.isoformat()} 10:{int(self._rand(q, 'm') * 6)}5",
            "arrive_time": "",
            "layovers": layovers,
            "legs": [],
            "level": level,
            "typical": typical,
            "url": google_flights_url(q),
        }
