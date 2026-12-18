"""
Weather Agent — A2A HTTP server that wraps the weather-skills MCP server.

Externally: exposes A2A endpoints for other agents / coordinators.
Internally: connects to weather-skills/weather_server.py via MCP (stdio).

Usage:
    uv run weather_agent.py /absolute/path/to/weather-skills/weather_server.py
"""

import json
import re
import sys

# AsyncExitStack manages several async resources together (the stdio transport
# and MCP session); asynccontextmanager lets FastAPI use an async lifespan hook.
from contextlib import AsyncExitStack, asynccontextmanager

# Uvicorn runs the FastAPI application as an ASGI web server.
import uvicorn
# FastAPI defines the HTTP app and provides route decorators and request types.
from fastapi import FastAPI

# MCP client session handles protocol requests; server parameters describe the
# command and arguments used to launch the MCP server subprocess.
from mcp import ClientSession, StdioServerParameters
# stdio_client starts/connects to that subprocess using stdin and stdout.
from mcp.client.stdio import stdio_client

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
# City coordinates used to call the NWS forecast endpoint without geocoding
# ---------------------------------------------------------------------------

# Keys are normalized city names; values are latitude/longitude pairs in
# decimal degrees. Coordinates can also be supplied directly in a task.
CITY_COORDS: dict[str, tuple[float, float]] = {
    "austin": (30.2672, -97.7431),
    "houston": (29.7604, -95.3698),
    "dallas": (32.7767, -96.7970),
    "san antonio": (29.4241, -98.4936),
    "miami": (25.7617, -80.1918),
    "orlando": (28.5383, -81.3792),
    "tampa": (27.9506, -82.4572),
    "denver": (39.7392, -104.9903),
    "new york": (40.7128, -74.0060),
    "los angeles": (34.0522, -118.2437),
    "san francisco": (37.7749, -122.4194),
    "chicago": (41.8781, -87.6298),
    "seattle": (47.6062, -122.3321),
    "phoenix": (33.4484, -112.0740),
    "atlanta": (33.7490, -84.3880),
    "boston": (42.3601, -71.0589),
    "nashville": (36.1627, -86.7816),
    "portland": (45.5152, -122.6784),
}


# ---------------------------------------------------------------------------
# MCP bridge — launches the weather server and calls its tools over stdio
# ---------------------------------------------------------------------------

class MCPBridge:
    """Manage the stdio MCP session used by this A2A weather agent."""

    def __init__(self):
        """Initialize an empty MCP session and a resource cleanup stack."""
        # Set after connecting to the MCP process.
        self.session: ClientSession | None = None
        # Own the stdio transport and session so they can be closed together.
        self.exit_stack = AsyncExitStack()

    async def connect(self, server_path: str):
        """Launch the MCP server script and initialize a client session.

        Args:
            server_path: Path to the weather MCP server Python script.
        """
        # Configure the child process that stdio_client will launch.
        server_params = StdioServerParameters(
            command="python",
            args=[server_path],
            env=None,
        )
        # Enter the subprocess stdio transport and retain it until disconnect.
        stdio_transport = await self.exit_stack.enter_async_context(
            stdio_client(server_params)
        )
        stdio, write = stdio_transport
        # Build and initialize the MCP session over the process input/output.
        self.session = await self.exit_stack.enter_async_context(
            ClientSession(stdio, write)
        )
        await self.session.initialize()

        # Discover and display available tools to confirm the MCP connection.
        tools_resp = await self.session.list_tools()
        print(f"  MCP connected — tools: {[t.name for t in tools_resp.tools]}")

    async def call_tool(self, name: str, args: dict) -> str:
        """Call a named MCP tool and combine its text response blocks.

        Args:
            name: Name of the MCP tool to invoke.
            args: Input arguments expected by that tool.

        Returns:
            Concatenated text from the tool result's content blocks.
        """
        # Forward the request through the active MCP session.
        result = await self.session.call_tool(name, args)
        # The weather tools return text content; join all text blocks for analysis.
        text = ""
        for item in result.content:
            if hasattr(item, "text"):
                text += item.text
        return text

    async def disconnect(self):
        """Close the MCP session and its stdio subprocess transport."""
        await self.exit_stack.aclose()


# One shared bridge is used by FastAPI requests during this process's lifetime.
mcp_bridge = MCPBridge()

# ---------------------------------------------------------------------------
# Weather parsing and rule-based assessment (no LLM needed)
# ---------------------------------------------------------------------------

def _parse_temperature(forecast_text: str) -> list[int]:
    """Extract integer temperature values from formatted forecast text.

    The MCP forecast tool emits lines such as ``Temperature: 72F``; this
    regular expression collects each numeric value for high/low calculations.
    """
    return [int(t) for t in re.findall(r"Temperature:\s*(\d+)", forecast_text)]


def _check_precipitation(forecast_text: str) -> bool:
    """Return whether the forecast contains a precipitation-related keyword.

    This is a simple text check, not a structured probability calculation.
    """
    # Normalize case so keyword detection does not depend on forecast wording.
    keywords = ["rain", "storm", "thunder", "shower", "snow", "sleet", "hail"]
    lower = forecast_text.lower()
    return any(kw in lower for kw in keywords)


def _check_high_wind(forecast_text: str) -> bool:
    """Return whether a forecast wind speed exceeds 25 mph.

    The regular expression handles simple values and ranges such as
    ``10 to 30 mph``; each captured first value is checked against the threshold.
    """
    # The forecast text includes wind speeds in mph, sometimes as a range.
    wind_speeds = re.findall(r"(\d+)\s*(?:to\s*\d+\s*)?mph", forecast_text.lower())
    return any(int(w) > 25 for w in wind_speeds)


def assess_weather(alerts_text: str, forecast_text: str, time_pref: str = "") -> dict:
    """Convert raw alert and forecast text into a structured recommendation.

    Args:
        alerts_text: Text returned by the MCP ``get_alerts`` tool.
        forecast_text: Text returned by the MCP ``get_forecast`` tool.
        time_pref: Optional requested time period, such as ``evening``.

    Returns:
        Assessment fields including recommendation, concerns, temperatures,
        condition flags, and truncated source text.

    The rule set flags temperatures above 95F or below 40F, precipitation,
    winds above 25 mph, and active alerts. It may soften an afternoon heat
    concern when an evening preference and cooler nighttime forecast are present.
    """
    # Start with raw values derived from the forecast so each rule can add
    # understandable concerns to the final result.
    concerns = []
    temps = _parse_temperature(forecast_text)

    # Temperature: summarize the forecast span and add concerns outside the
    # configured 40-95F comfort range.
    high_temp = max(temps) if temps else None
    low_temp = min(temps) if temps else None
    if high_temp and high_temp > 95:
        concerns.append(f"High temperature: {high_temp}F — heat risk")
    if low_temp and low_temp < 40:
        concerns.append(f"Low temperature: {low_temp}F — cold risk")

    # Precipitation: flag forecasts mentioning rain, storms, or snow conditions.
    if _check_precipitation(forecast_text):
        concerns.append("Precipitation in forecast — rain/storm risk")

    # Wind: flag any parsed speed over the 25 mph concern threshold.
    if _check_high_wind(forecast_text):
        concerns.append("High winds (>25 mph) — structural/comfort risk")

    # Alerts: the MCP tool returns a specific no-alerts phrase when clear.
    has_alerts = "no active weather alerts" not in alerts_text.lower()
    if has_alerts:
        concerns.append("Active weather alerts — check details")

    # Recommendation: alerts, heat, or storm risk are sufficient for CAUTION;
    # multiple other concerns also result in CAUTION.
    if any("heat risk" in c or "storm risk" in c for c in concerns) or has_alerts:
        recommendation = "CAUTION"
    elif len(concerns) >= 2:
        recommendation = "CAUTION"
    elif not concerns:
        recommendation = "GO"
    else:
        recommendation = "GO"

    # If an evening trip is requested and the forecast mentions night/tonight,
    # remove the afternoon heat concern because the activity is shifted later.
    if time_pref == "evening" and high_temp and high_temp > 95:
        # Use forecast wording as a basic signal that nighttime periods are covered.
        evening_ok = "tonight" in forecast_text.lower() or "night" in forecast_text.lower()
        if evening_ok:
            concerns = [c for c in concerns if "High temperature" not in c]
            concerns.append(f"Afternoon high of {high_temp}F avoided — evening temps expected lower")
            if len(concerns) <= 1 and not has_alerts:
                recommendation = "GO"

    # Return both derived assessment fields and brief raw source excerpts so
    # coordinators can inspect the evidence behind the recommendation.
    return {
        "recommendation": recommendation,
        "concerns": concerns,
        "high_temp": high_temp,
        "low_temp": low_temp,
        "has_precipitation": _check_precipitation(forecast_text),
        "has_high_wind": _check_high_wind(forecast_text),
        "has_active_alerts": has_alerts,
        "time_preference": time_pref or "any",
        "raw_alerts": alerts_text[:500],
        "raw_forecast": forecast_text[:500],
    }


# ---------------------------------------------------------------------------
# FastAPI lifecycle, Agent Card, and A2A task endpoints
# ---------------------------------------------------------------------------

# This script expects the MCP server's path as its first command-line argument.
SERVER_SCRIPT_PATH = sys.argv[1] if len(sys.argv) > 1 else None


# Turns this async generator into a context manager: FastAPI runs the code
# before yield during startup and the code after yield during shutdown.
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Connect to the MCP server at startup and disconnect during shutdown."""
    # An MCP server path is required because the A2A agent delegates all weather
    # data retrieval to that separate process.
    if not SERVER_SCRIPT_PATH:
        print("ERROR: Usage: python weather_agent.py <path_to_weather_server.py>")
        sys.exit(1)
    print("Weather Agent starting...")
    print(f"  Connecting to MCP server: {SERVER_SCRIPT_PATH}")
    # Establish MCP before accepting A2A tasks.
    await mcp_bridge.connect(SERVER_SCRIPT_PATH)
    print("  Weather Agent ready on http://localhost:5001")
    # Yield control to FastAPI while it handles incoming HTTP requests.
    yield
    # Close the MCP session and child process when FastAPI shuts down.
    await mcp_bridge.disconnect()


# FastAPI application whose lifespan manages the underlying MCP connection.
app = FastAPI(lifespan=lifespan)


# Publish this agent's identity and single weather-assessment capability.
AGENT_CARD = AgentCard(
    name="Weather Agent",
    description="Assesses weather conditions for outdoor events using NWS data. "
                "Provides GO/CAUTION/NO-GO recommendations based on temperature, "
                "precipitation, wind, and active alerts.",
    url="http://localhost:5001",
    version="1.0",
    capabilities=AgentCapabilities(streaming=False),
    skills=[
        AgentSkill(
            id="assess_weather",
            name="Weather Assessment",
            description="Evaluate weather conditions for a location and provide "
                        "a safety recommendation for outdoor events.",
            tags=["weather", "safety", "outdoor"],
            examples=[
                "Assess weather for Austin TX this Saturday",
                "Is it safe to hold an outdoor concert in Miami?",
            ],
        ),
    ],
)


@app.get("/.well-known/agent.json")
async def get_agent_card():
    """Return the Weather Agent Card for coordinator discovery."""
    # Convert the Pydantic AgentCard to a JSON-compatible dictionary.
    return AGENT_CARD.model_dump()


@app.post("/a2a/tasks/send")
async def handle_task(request: TaskSendRequest):
    """Handle a weather-assessment task and return an A2A task response.

    The task data may provide coordinates directly. If it does not, the city
    name is resolved through ``CITY_COORDS``. The agent then calls the MCP
    alerts and forecast tools and packages the assessment into its response.
    """
    # Read the structured payload from the incoming A2A message.
    data = extract_data(request.message)

    # Read location and optional timing inputs, applying a default state when
    # the caller leaves it out.
    city = data.get("city", "").lower()
    state = data.get("state", "TX")
    latitude = data.get("latitude")
    longitude = data.get("longitude")
    time_pref = data.get("time_preference", "")

    # Resolve missing coordinates from the built-in city lookup.
    if (not latitude or not longitude) and city in CITY_COORDS:
        latitude, longitude = CITY_COORDS[city]

    # Return a failed A2A task if the agent cannot determine a forecast location.
    if not latitude or not longitude:
        return TaskSendResponse(
            id=request.id,
            status=TaskStatus(state=TaskState.FAILED),
            messages=[make_agent_message(
                text=f"Cannot resolve coordinates for city: {data.get('city', 'unknown')}",
                data={"error": "unknown_city"},
            )],
        )

    # Request active alerts for the state and a location-specific forecast,
    # retaining the text returned by each MCP tool for the assessment below.
    print(f"  Task {request.id[:8]}... | get_alerts(state={state})")
    alerts_text = await mcp_bridge.call_tool("get_alerts", {"state": state})

    print(f"  Task {request.id[:8]}... | get_forecast(lat={latitude}, lon={longitude})")
    forecast_text = await mcp_bridge.call_tool(
        "get_forecast", {"latitude": latitude, "longitude": longitude}
    )

    # Apply the local rule-based checks to the two MCP tool responses.
    assessment = assess_weather(alerts_text, forecast_text, time_pref)
    print(f"  Task {request.id[:8]}... | recommendation={assessment['recommendation']}")

    # Mark the task completed and return both readable text and structured data.
    return TaskSendResponse(
        id=request.id,
        status=TaskStatus(state=TaskState.COMPLETED),
        messages=[make_agent_message(
            text=f"Weather assessment for {data.get('city', 'unknown')}, {state}: "
                 f"{assessment['recommendation']}",
            data=assessment,
        )],
    )


if __name__ == "__main__":
    # Serve the A2A HTTP API on the port advertised in the Agent Card.
    uvicorn.run(app, host="0.0.0.0", port=5001)
