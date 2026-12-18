"""
Travel Advisor Agent — A2A HTTP server for travel cost and event impact data.

Reads local mock travel data and serves it through the A2A protocol.

Usage:
    uv run travel_agent.py
"""

import json
import re
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from a2a_protocol import (
    AgentCard,
    AgentCapabilities,
    AgentSkill,
    TaskSendRequest,
    TaskSendResponse,
    TaskState,
    TaskStatus,
    extract_data,
    make_agent_message,
)


# ---------------------------------------------------------------------------
# Travel data loaded from the local mock database
# ---------------------------------------------------------------------------

# Keep the full dataset and a lowercase city-name index in memory while the
# server is running. The index makes destination lookup case-insensitive.
TRAVEL_DATA: list[dict] = []
CITY_INDEX: dict[str, dict] = {}


def load_travel_data() -> None:
    """Load travel_data.json and build an index by normalized city name.

    The JSON file is stored next to this module. The city index lets request
    handlers find a destination without scanning the full dataset each time.
    """
    global TRAVEL_DATA, CITY_INDEX
    travel_path = Path(__file__).parent / "travel_data.json"
    TRAVEL_DATA = json.loads(travel_path.read_text())
    # Normalize keys once at startup so later lookups can use lowercase names.
    CITY_INDEX = {
        city["city"].strip().lower(): city
        for city in TRAVEL_DATA
    }
    print(f"  Loaded {len(TRAVEL_DATA)} cities from {travel_path.name}")


def _find_city(city: str) -> dict | None:
    """Find a destination record by city name or supported alias.

    Args:
        city: Destination name supplied by the A2A request.

    Returns:
        The matching city record, or ``None`` if it is not in the dataset.
    """
    # Normalize whitespace and case, then translate common abbreviations
    # before querying the prebuilt city index.
    key = city.strip().lower()
    aliases = {
        "nyc": "new york",
        "new york city": "new york",
        "la": "los angeles",
        "sfo": "san francisco",
        "dc": "washington",
    }
    key = aliases.get(key, key)
    return CITY_INDEX.get(key)


def _resolve_origin(origin: str) -> str:
    """Normalize an origin name to a flight/time data key.

    Args:
        origin: Origin name supplied in the task request.

    Returns:
        A canonical supported origin name when recognized; otherwise the
        trimmed original value, which will later result in a missing-data
        response if it is not a key in the dataset.
    """
    # Resolve common short names to the exact capitalization used by the JSON.
    key = origin.strip().lower()
    aliases = {
        "nyc": "New York",
        "new york city": "New York",
        "la": "Los Angeles",
    }
    if key in aliases:
        return aliases[key]
    # Match the supported origin list without requiring case-sensitive input.
    for city_name in ("New York", "Los Angeles", "Chicago", "Dallas", "Atlanta"):
        if city_name.lower() == key:
            return city_name
    return origin.strip()


# ---------------------------------------------------------------------------
# Travel comparison: estimate and rank destination costs
# ---------------------------------------------------------------------------

def compare_travel_costs(
    cities: list[dict],
    origin: str,
    trip_duration_days: int | None = None,
) -> dict:
    """Compare estimated flight and hotel costs for the requested cities.

    Args:
        cities: Destination dictionaries (or names) to compare.
        origin: Departure city used to look up flight prices and travel times.
        trip_duration_days: Number of hotel nights used for cost estimates.

    Returns:
        A result dictionary with per-city estimates, cost ranks, and the
        cheapest and most expensive destinations among cities with valid data.

    Peak-season surcharges are applied to the hotel rate before calculating
    the trip estimate. Events are included as context but do not change prices.
    """
    # Use one night when duration is missing, invalid, or non-positive, and
    # canonicalize the origin to match the keys in travel_data.json.
    duration = trip_duration_days if isinstance(trip_duration_days, int) and trip_duration_days > 0 else 1
    resolved_origin = _resolve_origin(origin)
    comparisons = []

    # Build one estimate for each requested destination, retaining an error
    # entry for unknown cities rather than silently dropping them.
    for city_request in cities:
        city_name = city_request.get("city", "") if isinstance(city_request, dict) else str(city_request)
        city_data = _find_city(city_name)
        if not city_data:
            comparisons.append({
                "city": city_name,
                "error": "city_not_in_travel_data",
            })
            continue

        # Look up destination-specific price and travel time from this origin.
        flight_cost = city_data["flights"].get(resolved_origin)
        hotel_per_night = city_data["avg_hotel_per_night"]

        # Add the configured peak-season percentage to the nightly hotel rate.
        if city_data.get("peak_season"):
            surcharge_pct = city_data.get("peak_season_surcharge_pct", 0)
            adjusted_hotel = round(hotel_per_night * (1 + surcharge_pct / 100), 2)
        else:
            surcharge_pct = 0
            adjusted_hotel = hotel_per_night

        travel_time = city_data["travel_time_hours"].get(resolved_origin)
        # A destination is not comparable if either origin-specific value is absent.
        if flight_cost is None or travel_time is None:
            comparisons.append({
                "city": city_data["city"],
                "error": "origin_not_in_travel_data",
                "origin": resolved_origin,
            })
            continue

        # Estimate total cost as one flight plus the adjusted nightly rate for
        # each trip day, and attach events for the coordinator's reasoning.
        total_estimated = round(flight_cost + adjusted_hotel * duration, 2)
        comparisons.append({
            "city": city_data["city"],
            "flight_cost": flight_cost,
            "hotel_per_night": hotel_per_night,
            "adjusted_hotel_per_night": adjusted_hotel,
            "peak_season": city_data.get("peak_season", False),
            "peak_season_surcharge_pct": surcharge_pct,
            "total_estimated": total_estimated,
            "travel_time_hours": travel_time,
            "events": [
                {
                    "name": event["name"],
                    "impact": event["impact"],
                    "date_range": event["date_range"],
                    "description": event["description"],
                }
                for event in city_data.get("upcoming_events", [])
            ],
        })

    # Rank only destinations with successful estimates; error entries stay in
    # the original comparisons list but do not affect cheapest/most expensive.
    valid = [item for item in comparisons if "total_estimated" in item]
    valid.sort(key=lambda item: item["total_estimated"])
    for rank, item in enumerate(valid, start=1):
        item["cost_rank"] = rank

    return {
        "comparisons": comparisons,
        "cheapest": valid[0]["city"] if valid else None,
        "most_expensive": valid[-1]["city"] if valid else None,
        "origin": resolved_origin,
        "trip_duration_days": duration,
    }


# ---------------------------------------------------------------------------
# Date parsing and event/travel-date overlap checks
# ---------------------------------------------------------------------------

# Month names and abbreviations recognized by the lightweight date parser.
MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def _month_number(value: str) -> int | None:
    """Convert a month name or three-letter abbreviation to its month number."""
    return MONTHS.get(value.lower().rstrip("."))


def _date_ordinal(month: int, day: int) -> int:
    """Convert a month/day pair to its day-of-year number for range comparison."""
    return date(2024, month, day).timetuple().tm_yday


def _parse_month_range(text: str) -> tuple[int, int] | None:
    """Parse supported date expressions into inclusive day-of-year bounds.

    Recognizes ISO dates, numeric month/day dates, "next week", mid-March and
    mid-April, and month-name expressions/ranges. Returns ``None`` when the
    text does not contain a date expression this parser recognizes.
    """
    # Normalize whitespace first; use lowercase for matching while preserving
    # the original text for extracting date fragments.
    text = re.sub(r"\s+", " ", text.strip())
    lower = text.lower()
    today = date.today()

    # ISO date: YYYY-MM-DD. Year is not needed for this annual event matching.
    iso_match = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", lower)
    if iso_match:
        ordinal = _date_ordinal(int(iso_match.group(2)), int(iso_match.group(3)))
        return ordinal, ordinal

    # Numeric date: M/D, optionally followed by a two- or four-digit year.
    us_match = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/\d{2,4})?\b", lower)
    if us_match:
        month, day = int(us_match.group(1)), int(us_match.group(2))
        ordinal = _date_ordinal(month, day)
        return ordinal, ordinal

    # Resolve "next week" to the next Monday through Sunday relative to today.
    if "next week" in lower:
        start = today + timedelta(days=7 - today.weekday())
        end = start + timedelta(days=6)
        return _date_ordinal(start.month, start.day), _date_ordinal(end.month, end.day)

    # Interpret these common approximate expressions as fixed 10-day windows.
    if "mid-march" in lower:
        return _date_ordinal(3, 11), _date_ordinal(3, 20)
    if "mid-april" in lower:
        return _date_ordinal(4, 11), _date_ordinal(4, 20)

    # Locate full or abbreviated month names for the general month parser.
    month_matches = list(re.finditer(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
        r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|"
        r"nov(?:ember)?|dec(?:ember)?)\b",
        lower,
    ))
    if not month_matches:
        return None

    # Find an optional day immediately following a month token.
    def get_day(match_text: str, start_pos: int) -> int | None:
        """Return a day number if one follows the given position."""
        tail = match_text[start_pos:]
        day_match = re.match(r"\s+(\d{1,2})(?:st|nd|rd|th)?", tail)
        if day_match:
            return int(day_match.group(1))
        return None

    # Read the first month and its optional starting day (default is day 1).
    first_month = _month_number(month_matches[0].group(1))
    first_after_month = text[month_matches[0].end():]
    first_day_match = re.match(r"\s+(\d{1,2})(?:st|nd|rd|th)?", first_after_month)
    first_day = int(first_day_match.group(1)) if first_day_match else 1

    # With two month names, treat the expression as a range across those months;
    # if no ending day is supplied, use day 31 for the ending month.
    if len(month_matches) > 1:
        second_month = _month_number(month_matches[1].group(1))
        second_after_month = text[month_matches[1].end():]
        second_day_match = re.match(r"\s+(\d{1,2})(?:st|nd|rd|th)?", second_after_month)
        last_day = int(second_day_match.group(1)) if second_day_match else 31
        return (
            _date_ordinal(first_month, first_day),
            _date_ordinal(second_month, last_day),
        )

    # For one month, use any day numbers after it as the range endpoints.
    day_numbers = [int(value) for value in re.findall(r"\b(\d{1,2})(?:st|nd|rd|th)?\b", first_after_month)]
    if day_numbers:
        last_day = max(day_numbers)
        # A lone date such as "March 15" should have no 31-day fallback.
        if len(day_numbers) == 1:
            last_day = day_numbers[0]
        return (
            _date_ordinal(first_month, first_day),
            _date_ordinal(first_month, last_day),
        )

    # A month without a day covers its full calendar month.
    month_name_match = re.search(r"\b([a-z]+)\b", lower)
    return _date_ordinal(first_month, 1), _date_ordinal(first_month, 31)


def _ranges_overlap(left: tuple[int, int] | None, right: tuple[int, int] | None) -> bool:
    """Return whether two inclusive date ranges overlap.

    The inputs are day-of-year start/end pairs. Reversed pairs are normalized
    before the standard interval-overlap comparison.
    """
    # Missing ranges cannot overlap because there is no usable date information.
    if not left or not right:
        return False
    left_start, left_end = left
    right_start, right_end = right

    # Normalize reversed input ranges so callers can use either endpoint order.
    if left_start > left_end:
        left_start, left_end = left_end, left_start
    if right_start > right_end:
        right_start, right_end = right_end, right_start
    return left_start <= right_end and right_start <= left_end


def check_events_impact(city: str, travel_dates: str = "") -> dict:
    """Find a city's events that overlap the requested travel dates.

    Args:
        city: Destination city to look up in the local travel dataset.
        travel_dates: Human-readable dates, such as "March 7-15" or "next week".

    Returns:
        A dictionary containing overlapping events and an overall pricing
        impact. If no dates are provided, all listed upcoming events are
        returned. An unknown city returns an error result.
    """
    # Resolve the destination record; report an explicit error if it is absent.
    city_data = _find_city(city)
    if not city_data:
        return {
            "city": city,
            "events": [],
            "has_event_impact": False,
            "pricing_impact": "unknown",
            "error": "city_not_in_travel_data",
        }

    # Parse the requested interval once, then compare it with each event's dates.
    overlapping = []
    travel_range = _parse_month_range(travel_dates) if travel_dates else None
    for event in city_data.get("upcoming_events", []):
        event_range = _parse_month_range(event["date_range"])
        overlaps = not travel_dates or _ranges_overlap(travel_range, event_range)
        if overlaps:
            impact = event["impact"]
            # Translate each event's categorical impact into a practical cost
            # note that the coordinator can use in its recommendation.
            pricing_impact = "hotel_price_inflation" if impact == "high" else (
                "possible_crowding_or_mild_price_increase" if impact == "moderate" else "none"
            )
            overlapping.append({
                "name": event["name"],
                "date_range": event["date_range"],
                "impact": impact,
                "description": event["description"],
                "pricing_impact": pricing_impact,
            })

    # The strongest event impact determines the overall city-level result.
    has_high_impact = any(event["impact"] == "high" for event in overlapping)
    has_moderate_impact = any(event["impact"] == "moderate" for event in overlapping)
    return {
        "city": city_data["city"],
        "travel_dates": travel_dates,
        "events": overlapping,
        "has_event_impact": bool(overlapping),
        "pricing_impact": "high" if has_high_impact else (
            "moderate" if has_moderate_impact else "none"
        ),
    }


# ---------------------------------------------------------------------------
# FastAPI lifecycle, Agent Card, and A2A HTTP endpoints
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Load travel data when the API starts and announce readiness."""
    # Load once at startup so request handlers can use the in-memory city index.
    print("Travel Advisor Agent starting...")
    load_travel_data()
    print("  Travel Advisor Agent ready on http://localhost:5003")
    # Yield control to FastAPI while it serves requests.
    yield


# FastAPI application configured to run the startup/shutdown lifecycle above.
app = FastAPI(lifespan=lifespan)


# Publish this agent's identity and supported operations for A2A discovery.
AGENT_CARD = AgentCard(
    name="Travel Advisor Agent",
    description="Provides travel logistics data including flight costs, "
                "hotel prices, travel times, and upcoming events/festivals "
                "that may affect trip planning.",
    url="http://localhost:5003",
    version="1.0",
    capabilities=AgentCapabilities(streaming=False),
    skills=[
        AgentSkill(
            id="compare_travel_costs",
            name="Compare Travel Costs",
            description="Compare flight, hotel, and total costs across cities.",
            tags=["travel", "cost", "flights", "hotels"],
            examples=[
                "Compare Austin, Miami, and Denver from New York",
            ],
        ),
        AgentSkill(
            id="check_events_impact",
            name="Check Events Impact",
            description="Check whether upcoming events or festivals affect "
                        "pricing or availability in target cities.",
            tags=["events", "festivals", "pricing"],
            examples=[
                "Check SXSW impact in Austin for March 7-15",
            ],
        ),
    ],
)


@app.get("/.well-known/agent.json")
async def get_agent_card():
    """Return the Travel Advisor Agent Card for coordinator discovery."""
    # Serialize the Pydantic model into a JSON-compatible dictionary.
    return AGENT_CARD.model_dump()


@app.post("/a2a/tasks/send")
async def handle_task(request: TaskSendRequest):
    """Handle an A2A request for cost comparison or event impact.

    The request's structured data selects an action. The chosen helper's result
    is returned in a completed task response; unsupported actions return a
    failed task response.
    """
    # Extract the structured task payload and default to cost comparison when
    # the caller does not specify an action.
    data = extract_data(request.message)
    action = data.get("action", "compare_travel_costs")

    # Cost comparison accepts multiple destinations in one task.
    if action == "compare_travel_costs":
        cities = data.get("cities", [])
        origin = data.get("origin", "")
        duration = data.get("trip_duration_days")
        print(
            f"  Task {request.id[:8]}... | action={action} "
            f"origin={origin} cities={[c.get('city', c) if isinstance(c, dict) else c for c in cities]}"
        )
        result = compare_travel_costs(cities, origin, duration)
        # Include a short human-readable status alongside the structured result.
        text = (
            f"Compared {len(result['comparisons'])} city/cities from {result['origin']}; "
            f"cheapest={result['cheapest'] or 'unknown'}"
        )
        print(
            f"  Task {request.id[:8]}... | cheapest={result['cheapest']} "
            f"most_expensive={result['most_expensive']}"
        )
    # Event lookup checks one destination against the requested travel dates.
    elif action == "check_events_impact":
        city = data.get("city", "")
        travel_dates = data.get("travel_dates", "")
        print(
            f"  Task {request.id[:8]}... | action={action} "
            f"city={city} travel_dates={travel_dates or 'unspecified'}"
        )
        result = check_events_impact(city, travel_dates)
        # Summarize the result for clients that display task text.
        text = (
            f"Checked event impact for {result['city']}; "
            f"pricing impact={result['pricing_impact']}"
        )
        print(
            f"  Task {request.id[:8]}... | events={len(result['events'])} "
            f"pricing_impact={result['pricing_impact']}"
        )
    else:
        # Reject unrecognized operations with an explicit failed task response.
        print(f"  Task {request.id[:8]}... | action={action} (unsupported)")
        return TaskSendResponse(
            id=request.id,
            status=TaskStatus(state=TaskState.FAILED),
            messages=[make_agent_message(
                text=f"Unsupported travel action: {action}",
                data={"error": "unsupported_action", "action": action},
            )],
        )

    # Return the selected action's text summary and structured result data.
    return TaskSendResponse(
        id=request.id,
        status=TaskStatus(state=TaskState.COMPLETED),
        messages=[make_agent_message(text=text, data=result)],
    )


if __name__ == "__main__":
    # Start the HTTP server on the port advertised by the Agent Card.
    uvicorn.run(app, host="0.0.0.0", port=5003)
