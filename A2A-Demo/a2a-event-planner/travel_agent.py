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
# Travel data
# ---------------------------------------------------------------------------

TRAVEL_DATA: list[dict] = []
CITY_INDEX: dict[str, dict] = {}


def load_travel_data() -> None:
    global TRAVEL_DATA, CITY_INDEX
    travel_path = Path(__file__).parent / "travel_data.json"
    TRAVEL_DATA = json.loads(travel_path.read_text())
    CITY_INDEX = {
        city["city"].strip().lower(): city
        for city in TRAVEL_DATA
    }
    print(f"  Loaded {len(TRAVEL_DATA)} cities from {travel_path.name}")


def _find_city(city: str) -> dict | None:
    """Resolve a city name with a few common aliases."""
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
    """Resolve origin aliases to the keys used in travel_data.json."""
    key = origin.strip().lower()
    aliases = {
        "nyc": "New York",
        "new york city": "New York",
        "la": "Los Angeles",
    }
    if key in aliases:
        return aliases[key]
    for city_name in ("New York", "Los Angeles", "Chicago", "Dallas", "Atlanta"):
        if city_name.lower() == key:
            return city_name
    return origin.strip()


# ---------------------------------------------------------------------------
# Travel comparison logic
# ---------------------------------------------------------------------------

def compare_travel_costs(
    cities: list[dict],
    origin: str,
    trip_duration_days: int | None = None,
) -> dict:
    """Compare flight, hotel, and estimated trip costs across cities."""
    duration = trip_duration_days if isinstance(trip_duration_days, int) and trip_duration_days > 0 else 1
    resolved_origin = _resolve_origin(origin)
    comparisons = []

    for city_request in cities:
        city_name = city_request.get("city", "") if isinstance(city_request, dict) else str(city_request)
        city_data = _find_city(city_name)
        if not city_data:
            comparisons.append({
                "city": city_name,
                "error": "city_not_in_travel_data",
            })
            continue

        flight_cost = city_data["flights"].get(resolved_origin)
        hotel_per_night = city_data["avg_hotel_per_night"]
        if city_data.get("peak_season"):
            surcharge_pct = city_data.get("peak_season_surcharge_pct", 0)
            adjusted_hotel = round(hotel_per_night * (1 + surcharge_pct / 100), 2)
        else:
            surcharge_pct = 0
            adjusted_hotel = hotel_per_night

        travel_time = city_data["travel_time_hours"].get(resolved_origin)
        if flight_cost is None or travel_time is None:
            comparisons.append({
                "city": city_data["city"],
                "error": "origin_not_in_travel_data",
                "origin": resolved_origin,
            })
            continue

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
# Date and event impact logic
# ---------------------------------------------------------------------------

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
    return MONTHS.get(value.lower().rstrip("."))


def _date_ordinal(month: int, day: int) -> int:
    return date(2024, month, day).timetuple().tm_yday


def _parse_month_range(text: str) -> tuple[int, int] | None:
    """Parse month/day ranges, including ranges that cross months."""
    text = re.sub(r"\s+", " ", text.strip())
    lower = text.lower()
    today = date.today()

    iso_match = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", lower)
    if iso_match:
        ordinal = _date_ordinal(int(iso_match.group(2)), int(iso_match.group(3)))
        return ordinal, ordinal

    us_match = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/\d{2,4})?\b", lower)
    if us_match:
        month, day = int(us_match.group(1)), int(us_match.group(2))
        ordinal = _date_ordinal(month, day)
        return ordinal, ordinal

    if "next week" in lower:
        start = today + timedelta(days=7 - today.weekday())
        end = start + timedelta(days=6)
        return _date_ordinal(start.month, start.day), _date_ordinal(end.month, end.day)

    if "mid-march" in lower:
        return _date_ordinal(3, 11), _date_ordinal(3, 20)
    if "mid-april" in lower:
        return _date_ordinal(4, 11), _date_ordinal(4, 20)

    month_matches = list(re.finditer(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
        r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|"
        r"nov(?:ember)?|dec(?:ember)?)\b",
        lower,
    ))
    if not month_matches:
        return None

    def get_day(match_text: str, start_pos: int) -> int | None:
        tail = match_text[start_pos:]
        day_match = re.match(r"\s+(\d{1,2})(?:st|nd|rd|th)?", tail)
        if day_match:
            return int(day_match.group(1))
        return None

    first_month = _month_number(month_matches[0].group(1))
    first_after_month = text[month_matches[0].end():]
    first_day_match = re.match(r"\s+(\d{1,2})(?:st|nd|rd|th)?", first_after_month)
    first_day = int(first_day_match.group(1)) if first_day_match else 1

    if len(month_matches) > 1:
        second_month = _month_number(month_matches[1].group(1))
        second_after_month = text[month_matches[1].end():]
        second_day_match = re.match(r"\s+(\d{1,2})(?:st|nd|rd|th)?", second_after_month)
        last_day = int(second_day_match.group(1)) if second_day_match else 31
        return (
            _date_ordinal(first_month, first_day),
            _date_ordinal(second_month, last_day),
        )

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

    month_name_match = re.search(r"\b([a-z]+)\b", lower)
    return _date_ordinal(first_month, 1), _date_ordinal(first_month, 31)


def _ranges_overlap(left: tuple[int, int] | None, right: tuple[int, int] | None) -> bool:
    if not left or not right:
        return False
    left_start, left_end = left
    right_start, right_end = right
    if left_start > left_end:
        left_start, left_end = left_end, left_start
    if right_start > right_end:
        right_start, right_end = right_end, right_start
    return left_start <= right_end and right_start <= left_end


def check_events_impact(city: str, travel_dates: str = "") -> dict:
    """Check whether upcoming events overlap the requested travel dates."""
    city_data = _find_city(city)
    if not city_data:
        return {
            "city": city,
            "events": [],
            "has_event_impact": False,
            "pricing_impact": "unknown",
            "error": "city_not_in_travel_data",
        }

    overlapping = []
    travel_range = _parse_month_range(travel_dates) if travel_dates else None
    for event in city_data.get("upcoming_events", []):
        event_range = _parse_month_range(event["date_range"])
        overlaps = not travel_dates or _ranges_overlap(travel_range, event_range)
        if overlaps:
            impact = event["impact"]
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
# FastAPI app with A2A endpoints
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    print("Travel Advisor Agent starting...")
    load_travel_data()
    print("  Travel Advisor Agent ready on http://localhost:5003")
    yield


app = FastAPI(lifespan=lifespan)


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
    return AGENT_CARD.model_dump()


@app.post("/a2a/tasks/send")
async def handle_task(request: TaskSendRequest):
    """Handle an incoming A2A task for cost comparison or event impact."""
    data = extract_data(request.message)
    action = data.get("action", "compare_travel_costs")

    if action == "compare_travel_costs":
        cities = data.get("cities", [])
        origin = data.get("origin", "")
        duration = data.get("trip_duration_days")
        print(
            f"  Task {request.id[:8]}... | action={action} "
            f"origin={origin} cities={[c.get('city', c) if isinstance(c, dict) else c for c in cities]}"
        )
        result = compare_travel_costs(cities, origin, duration)
        text = (
            f"Compared {len(result['comparisons'])} city/cities from {result['origin']}; "
            f"cheapest={result['cheapest'] or 'unknown'}"
        )
        print(
            f"  Task {request.id[:8]}... | cheapest={result['cheapest']} "
            f"most_expensive={result['most_expensive']}"
        )
    elif action == "check_events_impact":
        city = data.get("city", "")
        travel_dates = data.get("travel_dates", "")
        print(
            f"  Task {request.id[:8]}... | action={action} "
            f"city={city} travel_dates={travel_dates or 'unspecified'}"
        )
        result = check_events_impact(city, travel_dates)
        text = (
            f"Checked event impact for {result['city']}; "
            f"pricing impact={result['pricing_impact']}"
        )
        print(
            f"  Task {request.id[:8]}... | events={len(result['events'])} "
            f"pricing_impact={result['pricing_impact']}"
        )
    else:
        print(f"  Task {request.id[:8]}... | action={action} (unsupported)")
        return TaskSendResponse(
            id=request.id,
            status=TaskStatus(state=TaskState.FAILED),
            messages=[make_agent_message(
                text=f"Unsupported travel action: {action}",
                data={"error": "unsupported_action", "action": action},
            )],
        )

    return TaskSendResponse(
        id=request.id,
        status=TaskStatus(state=TaskState.COMPLETED),
        messages=[make_agent_message(text=text, data=result)],
    )


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=5003)
