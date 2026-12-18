"""
MCP Weather Server — demonstrates all three MCP primitives:
  1. Tools      — get_alerts, get_forecast
  2. Resources  — state codes lookup, alert severity guide
  3. Prompts    — outdoor_event_readiness, severe_weather_briefing, multi_day_trip_planner
"""

import json
import httpx
from pathlib import Path

# FastMCP provides the high-level API for defining an MCP server and registering
# Python functions as tools, resources, and prompts.
from mcp.server.fastmcp import FastMCP

# Create the MCP server instance. The decorators below attach capabilities to it.
mcp = FastMCP("weather-skills")

# Shared settings for requests sent to the National Weather Service API.
NWS_API_BASE = "https://api.weather.gov"
USER_AGENT = "weather-skills-mcp/1.0"

# ---------------------------------------------------------------------------
# HTTP helper for National Weather Service requests
# ---------------------------------------------------------------------------

async def _nws_get(url: str) -> dict:
    """Request an NWS API URL and decode its JSON response.

    Args:
        url: Fully formed URL for an NWS API endpoint.

    Returns:
        The response body as a Python dictionary.

    Raises:
        httpx.HTTPStatusError: If the API responds with an unsuccessful status.
    """
    # Create a short-lived async HTTP client, send the request with the headers
    # required by NWS, and let httpx raise if the server reports an error.
    async with httpx.AsyncClient() as client:
        response = await client.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
            timeout=30.0,
        )
        response.raise_for_status()
        # Decode the JSON body for the calling resource or tool.
        return response.json()


# ===========================================================================
# RESOURCES — data exposed for clients and models to read by URI
# ===========================================================================

# Resource: provide a local lookup table for two-letter state abbreviations.
@mcp.resource("weather://state-codes")
def get_state_codes() -> str:
    """Return the JSON mapping of US state codes to full state names.

    Returns:
        The unmodified text contents of ``state_codes.json``.
    """
    # Resolve the data file relative to this server module so it works no
    # matter which directory the process was started from.
    state_codes_path = Path(__file__).parent / "state_codes.json"
    return state_codes_path.read_text()


# Resource: provide reference guidance for interpreting alert severity.
@mcp.resource("weather://alert-severity-guide")
def get_alert_severity_guide() -> str:
    """Return a JSON guide to NWS severity levels and alert product types.

    Returns:
        A formatted JSON string with severity descriptions, suggested actions,
        and a brief ranking of common alert types.
    """
    # Keep the reference data structured so an MCP client or model can inspect
    # each level and its recommended action separately.
    return json.dumps({
        "severity_levels": [
            {
                "level": "Extreme",
                "description": "Extraordinary threat to life or property",
                "action": "Take immediate action to protect life"
            },
            {
                "level": "Severe",
                "description": "Significant threat to life or property",
                "action": "Take action to protect life and property"
            },
            {
                "level": "Moderate",
                "description": "Possible threat to life or property",
                "action": "Be prepared to take action"
            },
            {
                "level": "Minor",
                "description": "Minimal threat to life or property",
                "action": "Monitor conditions and be aware"
            },
            {
                "level": "Unknown",
                "description": "Severity not yet determined",
                "action": "Stay informed and monitor updates"
            }
        ],
        "alert_types_ranked": [
            "Warning  — hazardous event is occurring or imminent",
            "Watch    — hazardous event is possible",
            "Advisory — weather event causing inconvenience but not life-threatening",
            "Statement— informational, follow-up to prior alerts"
        ]
    }, indent=2)


# ===========================================================================
# TOOLS — callable operations that fetch live weather information
# ===========================================================================

# Tool: look up active alerts for a US state and format them for a client.
@mcp.tool()
async def get_alerts(state: str) -> str:
    """Get active NWS weather alerts for a US state.

    Args:
        state: Two-letter US state code (e.g. CA, TX, NY)

    Returns:
        A readable summary of up to 20 alerts, or a no-alerts message.
    """
    # NWS filters the active alerts endpoint by the state's two-letter code.
    url = f"{NWS_API_BASE}/alerts/active?area={state.upper()}"
    data = await _nws_get(url)

    # The API returns alerts in its "features" collection. An empty collection
    # means there are no active alerts to summarize.
    features = data.get("features", [])
    if not features:
        return f"No active weather alerts for {state.upper()}."

    # Limit output size and select the details most useful for a briefing.
    alerts = []
    for feature in features[:20]:  # cap at 20
        props = feature.get("properties", {})
        alerts.append(
            f"Event: {props.get('event', 'Unknown')}\n"
            f"Severity: {props.get('severity', 'Unknown')}\n"
            f"Headline: {props.get('headline', 'No headline')}\n"
            f"Area: {props.get('areaDesc', 'Unknown area')}\n"
            f"Description: {props.get('description', 'No description')}\n"
        )

    # Separate individual alert summaries so the output is easy to scan.
    return f"Active alerts for {state.upper()}:\n\n" + "\n---\n".join(alerts)


# Tool: resolve coordinates to an NWS grid forecast and return near-term periods.
@mcp.tool()
async def get_forecast(latitude: float, longitude: float) -> str:
    """Get the forecast for a point identified by latitude and longitude.

    Args:
        latitude: Latitude of the location
        longitude: Longitude of the location

    Returns:
        A readable summary of up to five forecast periods.
    """
    # Step 1: ask NWS which forecast grid point serves these coordinates.
    points_url = f"{NWS_API_BASE}/points/{latitude},{longitude}"
    points_data = await _nws_get(points_url)

    # The points response contains the forecast URL for the matching grid cell.
    forecast_url = points_data["properties"]["forecast"]

    # Step 2: fetch the forecast data from the URL returned by the points lookup.
    forecast_data = await _nws_get(forecast_url)

    # Format the next five periods with their time labels, temperature, wind,
    # and detailed forecast text.
    periods = forecast_data["properties"]["periods"]
    forecasts = []
    for period in periods[:5]:  # next 5 periods
        forecasts.append(
            f"{period['name']}:\n"
            f"  Temperature: {period['temperature']}{period['temperatureUnit']}\n"
            f"  Wind: {period['windSpeed']} {period['windDirection']}\n"
            f"  Forecast: {period['detailedForecast']}\n"
        )

    return "Forecast:\n\n" + "\n".join(forecasts)


# ===========================================================================
# PROMPTS (SKILLS) — reusable task instructions exposed through MCP
# ===========================================================================

# Prompt: instruct a model to evaluate weather risks for an outdoor event.
@mcp.prompt()
def outdoor_event_readiness(location: str, date: str, event_type: str) -> str:
    """Build instructions for assessing weather readiness for an outdoor event.

    Args:
        location: City and state (e.g. "Austin, TX")
        date: Target date (e.g. "this Saturday", "March 15")
        event_type: Type of event (e.g. "wedding", "concert", "5K run")

    Returns:
        A prompt that directs an LLM to consult weather data, assess risks,
        recommend GO/CAUTION/NO-GO, and provide preparation steps.
    """
    # Interpolate the request details into the reusable event-assessment template.
    return f"""You are an outdoor event weather advisor. A user wants to hold a
{event_type} in {location} on {date}.

Follow these steps exactly:

1. First, read the resource `weather://state-codes` to confirm the state code.
2. Call `get_alerts` for the state to check for any active weather alerts.
3. Call `get_forecast` for the location coordinates (use your knowledge of the
   city's latitude/longitude).
4. Analyze the results and evaluate:
   - Temperature: Is it within a comfortable range (50-95F)?
   - Precipitation: Any rain/snow in the forecast?
   - Wind: Are winds above 25 mph?
   - Active alerts: Any warnings or watches for the area?
5. Provide a clear recommendation:
   - GO: Conditions are favorable. Proceed as planned.
   - CAUTION: Some concerns exist. List specific mitigations
     (e.g. tents, time shift, hydration stations, wind barriers).
   - NO-GO: Conditions are dangerous. Explain why and suggest the next
     best date from the forecast periods.
6. End with a concise packing/preparation checklist for the event organizer."""


# Prompt: instruct a model to turn state alerts into an actionable briefing.
@mcp.prompt()
def severe_weather_briefing(state: str) -> str:
    """Build instructions for a structured severe-weather briefing.

    Args:
        state: Two-letter US state code (e.g. CA, TX, NY)

    Returns:
        A prompt directing an LLM to inspect alerts, assess severity, use
        forecasts when needed, and recommend protective actions.
    """
    # Insert the requested state into the report instructions.
    return f"""You are an emergency weather briefer providing a structured
situation report for {state}.

Follow these steps exactly:

1. Read the resource `weather://alert-severity-guide` to understand severity levels.
2. Call `get_alerts` for {state}.
3. For each alert, classify it by severity: Extreme > Severe > Moderate > Minor.
4. If any Warning-level or Extreme alerts exist, call `get_forecast` for the
   center of the affected area to get the detailed outlook.
5. Produce a structured briefing in this format:

   ## Severe Weather Briefing: {state}
   **Status:** [ALL CLEAR / ADVISORY / WARNING / EMERGENCY]

   ### Active Alerts (sorted by severity)
   For each alert:
   - Type & severity
   - Affected areas
   - Time range
   - Key details

   ### Forecast Outlook
   Summary of the next 24-48 hours for affected regions.

   ### Recommended Actions
   Specific steps residents should take, based on the severity guide."""


# Prompt: instruct a model to compare forecast conditions across a trip route.
@mcp.prompt()
def multi_day_trip_planner(destinations: str) -> str:
    """Build instructions for a weather-aware multi-destination itinerary.

    Args:
        destinations: Comma-separated list of cities (e.g. "Miami FL, Austin TX, Denver CO")

    Returns:
        A prompt directing an LLM to check each destination and create an
        ordered itinerary with weather-aware activity and packing guidance.
    """
    # Insert the supplied destination list into the multi-city planning template.
    return f"""You are a travel weather planner helping optimize a multi-city trip.
The user wants to visit: {destinations}

Follow these steps exactly:

1. Read the resource `weather://state-codes` to confirm state codes.
2. For EACH destination:
   a. Call `get_alerts` for the state.
   b. Call `get_forecast` for the city coordinates.
3. Build a comparison table:
   | City | Temperature Range | Precipitation Risk | Wind | Active Alerts |
4. Recommend the optimal visit order based on:
   - Avoid cities with active weather warnings first
   - Visit cities with the best weather windows first
   - Group nearby cities together when weather is similar
5. For each city, suggest:
   - Best day/time window for outdoor activities
   - Weather-related items to pack
   - Any weather risks to watch for
6. End with a day-by-day itinerary recommendation."""


# ===========================================================================
# Entry point — start the MCP server over standard input/output
# ===========================================================================

if __name__ == "__main__":
    # stdio lets an MCP client launch this process and exchange protocol
    # messages through the process's standard input and output streams.
    mcp.run(transport="stdio")
