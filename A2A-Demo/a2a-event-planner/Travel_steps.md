# Travel Weather Comparator - Step-by-Step Guide

This demo extends the A2A multi-agent system with a travel comparison flow.
The Travel Coordinator discovers both the Weather Agent and Travel Advisor
Agent, compares candidate cities, detects conflicts, requests follow-up
analysis, and produces a final recommendation.

## What This Demo Covers

| Concept | How It Is Demonstrated |
|---|---|
| Agent discovery | The coordinator fetches Agent Cards from both agents |
| Parallel task delegation | Weather is assessed for each city while travel costs are compared |
| MCP + A2A | The Weather Agent uses MCP internally and A2A externally |
| Conflict detection | OpenRouter compares weather safety and travel value |
| Negotiation | The coordinator requests event or weather follow-up tasks |
| Final synthesis | OpenRouter creates a travel recommendation and comparison table |

## Architecture

```text
User
  |
  | Natural-language travel query
  v
Travel Coordinator (CLI + OpenRouter)
  |                              |
  | A2A HTTP :5001               | A2A HTTP :5003
  v                              v
Weather Agent                  Travel Advisor Agent
  |                              |
  | MCP stdio                    | Local JSON
  v                              v
weather_server.py              travel_data.json
```

The coordinator sends one weather task per destination and one travel cost
task containing all destinations. The Venue Agent on port 5002 is not used
by this flow.

## Prerequisites

- Python 3.13 or compatible for this project
- `uv` installed
- An OpenRouter API key
- The Weather MCP server at `A2A-Demo/weather-skills/weather_server.py`
- A valid `OPENROUTER_API_KEY` in `.env`

From the repository root, create the environment in the A2A project:

```bash
cd A2A-Demo/a2a-event-planner
uv sync
```

Create or update `.env`:

```text
OPENROUTER_API_KEY=sk-or-your-key
```

---

## Step 1: Start the Weather Agent

Use the absolute path to the MCP weather server. In Terminal 1:

```bash
cd /absolute/path/to/MCP_Skills_A2A_ToyExample/A2A-Demo/a2a-event-planner
uv run weather_agent.py /absolute/path/to/MCP_Skills_A2A_ToyExample/A2A-Demo/weather-skills/weather_server.py
```

Expected startup output:

```text
Weather Agent starting...
  Connecting to MCP server: /absolute/path/to/weather_server.py
  MCP connected — tools: ['get_alerts', 'get_forecast']
  Weather Agent ready on http://localhost:5001
INFO:     Uvicorn running on http://0.0.0.0:5001
```

The Weather Agent exposes port 5001.

---

## Step 2: Start the Travel Advisor Agent

In Terminal 2:

```bash
cd /absolute/path/to/MCP_Skills_A2A_ToyExample/A2A-Demo/a2a-event-planner
uv run travel_agent.py
```

Expected startup output:

```text
Travel Advisor Agent starting...
  Loaded 10 cities from travel_data.json
  Travel Advisor Agent ready on http://localhost:5003
INFO:     Uvicorn running on http://0.0.0.0:5003
```

The Travel Advisor Agent exposes port 5003.

---

## Step 3: Start the Travel Coordinator

In Terminal 3:

```bash
cd /absolute/path/to/MCP_Skills_A2A_ToyExample/A2A-Demo/a2a-event-planner
uv run travel_coordinator.py
```

Expected prompt:

```text
╔══════════════════════════════════════════╗
║     A2A Travel Comparator — Coordinator  ║
╠══════════════════════════════════════════╣
║  Weather Agent  → localhost:5001         ║
║  Travel Agent   → localhost:5003         ║
╚══════════════════════════════════════════╝

Type a travel comparison query, or 'quit' to exit.
Example: Compare Austin, Miami, and Denver from NYC next week
```

---

## Step 4: Verify Agent Discovery

Before submitting a full query, verify both Agent Cards.

```bash
curl http://localhost:5001/.well-known/agent.json | python -m json.tool
curl http://localhost:5003/.well-known/agent.json | python -m json.tool
```

The Weather Agent card should contain the `assess_weather` skill. The Travel
Advisor card should contain `compare_travel_costs` and
`check_events_impact`.

---

## Step 5: Run a Travel Comparison

Enter a query in the coordinator:

```text
Query: Compare Austin, Miami, and Denver for a trip from NYC next week
```

The coordinator performs the following phases.

### Phase 1: Discovery

The coordinator fetches both Agent Cards and prints their names and skills.
It does not discover or call the Venue Agent.

### Phase 2: Parse the Query

The coordinator sends the query to OpenRouter and extracts:

- Destination cities and states
- Origin city
- Travel dates
- Preferences
- Trip duration, if specified

The query must identify at least two valid destination cities and an origin
city.

### Round 1: Parallel Initial Assessment

For each destination, the coordinator sends:

```json
{
  "action": "assess_weather",
  "city": "Austin",
  "state": "TX"
}
```

It simultaneously sends one travel task:

```json
{
  "action": "compare_travel_costs",
  "cities": [
    {"city": "Austin", "state": "TX"},
    {"city": "Miami", "state": "FL"},
    {"city": "Denver", "state": "CO"}
  ],
  "origin": "New York",
  "trip_duration_days": 5
}
```

The Weather Agent calls:

```text
get_alerts(state)
get_forecast(latitude, longitude)
```

It returns a GO, CAUTION, or NO-GO-style assessment plus temperatures,
precipitation, wind, and alert data.

The Travel Advisor reads `travel_data.json`, calculates flight, hotel,
travel time, event, and peak-season effects, and ranks cities by total cost.

The coordinator prints a round summary with each city's weather recommendation
and a cost table.

### Round 2: Conflict Detection and Resolution

The coordinator sends the Round 1 results to OpenRouter with instructions to
identify conflicts such as:

- The best weather city is also the most expensive
- The cheapest city has weather concerns
- An event or festival is driving prices up
- A city has unsafe weather

Possible follow-up tasks include:

```json
{
  "action": "check_events_impact",
  "city": "Austin",
  "travel_dates": "next week"
}
```

or:

```json
{
  "action": "assess_weather",
  "city": "Miami",
  "state": "FL",
  "time_preference": "morning"
}
```

If the analysis identifies NO-GO cities, they are removed from the remaining
travel comparison. The Travel Agent is then called again with only the
remaining cities.

### Round 3: Final Synthesis

The coordinator combines the parsed query, initial weather, initial travel
data, conflict analysis, and any follow-up results. OpenRouter returns a
complete Markdown recommendation containing:

- Winner
- Comparison table
- City-by-city breakdown
- Eliminated cities
- Negotiation summary
- Packing and travel tips

---

## Step 6: Try the Example Scenarios

### Agreement Scenario

```text
Query: Compare Denver and Austin from Chicago
```

No conflict is required if both weather assessments and costs are acceptable.

### Weather versus Cost Scenario

```text
Query: Compare Miami, Denver, and Austin from New York next week
```

The coordinator may compare Denver's better weather against Miami's lower
cost and ask the relevant agents for event or morning-weather follow-ups.

### Event Price Spike Scenario

```text
Query: Compare Austin and Nashville from Los Angeles in mid-March
```

The Travel Advisor may detect SXSW overlap in Austin and report the
associated hotel cost impact.

### Elimination Scenario

```text
Query: Compare Miami, Houston, and Denver from Chicago
```

A severe weather result can cause a city to be excluded from the remaining
travel comparison.

---

## Step 7: Observe Both Agent Terminals

### Terminal 1 - Weather Agent

For every weather task, the terminal should show MCP calls:

```text
Task abc12345... | get_alerts(state=TX)
Task abc12345... | get_forecast(lat=30.2672, lon=-97.7431)
Task abc12345... | recommendation=CAUTION
```

The same pattern should appear once for each destination and for any
Round 2 weather adjustment.

### Terminal 2 - Travel Advisor Agent

Round 1 should show a cost lookup:

```text
Task def67890... | action=compare_travel_costs origin=New York cities=['Austin', 'Miami', 'Denver']
Task def67890... | cheapest=Denver most_expensive=Miami
```

Round 2 event checks should show:

```text
Task ghi13579... | action=check_events_impact city=Austin travel_dates=next week
Task ghi13579... | events=1 pricing_impact=high
```

---

## Step 8: Exit and Stop the Demo

In the coordinator:

```text
Query: quit
```

Stop the agents with `Ctrl+C` in their terminal windows.

---

## Protocol and Task Reference

### Discovery

```text
GET http://localhost:5001/.well-known/agent.json
GET http://localhost:5003/.well-known/agent.json
```

### Weather Task

```json
{
  "action": "assess_weather",
  "city": "Denver",
  "state": "CO"
}
```

Optional Round 2 mitigation:

```json
{
  "action": "assess_weather",
  "city": "Denver",
  "state": "CO",
  "time_preference": "morning"
}
```

### Travel Cost Task

```json
{
  "action": "compare_travel_costs",
  "cities": [
    {"city": "Austin", "state": "TX"},
    {"city": "Denver", "state": "CO"}
  ],
  "origin": "Chicago",
  "trip_duration_days": 5
}
```

### Event Impact Task

```json
{
  "action": "check_events_impact",
  "city": "Austin",
  "travel_dates": "March 7-15"
}
```

---

## Troubleshooting

| Issue | Solution |
|---|---|
| Connection refused on port 5001 | Start the Weather Agent first |
| Connection refused on port 5003 | Start `travel_agent.py` in a separate terminal |
| Weather Agent cannot connect to MCP | Pass an absolute, correct path to `weather_server.py` |
| `ModuleNotFoundError: a2a_protocol` | Run commands from `A2A-Demo/a2a-event-planner` |
| OpenRouter errors | Verify `OPENROUTER_API_KEY` in `.env` |
| The origin is not found | Use New York, Los Angeles, Chicago, Dallas, or Atlanta |
| A city is not found in travel data | Compare only cities included in `travel_data.json` |
| Address already in use | Stop the process on the affected port, then restart the agent |
| Travel query has fewer than two cities | Include at least two destination cities |

Check a port's listener with:

```bash
lsof -iTCP:5001 -sTCP:LISTEN
lsof -iTCP:5003 -sTCP:LISTEN
```

---

## Project Structure

```text
A2A-Demo/
├── weather-skills/
│   └── weather_server.py
└── a2a-event-planner/
    ├── Travel_Comparator_Design_Architecture.md
    ├── Travel_steps.md
    ├── a2a_protocol.py
    ├── travel_data.json
    ├── travel_agent.py
    ├── travel_coordinator.py
    ├── weather_agent.py
    ├── venue_agent.py
    ├── coordinator.py
    └── pyproject.toml
```

---

## Success Criteria

1. The coordinator discovers both Agent Cards.
2. Round 1 produces a weather assessment for every city.
3. Round 1 produces a flight, hotel, travel time, and total-cost comparison.
4. Round 2 identifies a conflict when the data supports one and sends
   follow-up tasks as needed.
5. Round 2 eliminates NO-GO cities or adjusts costs/weather where required.
6. Round 3 produces a complete final recommendation and comparison table.
7. The Weather Agent terminal shows `get_alerts` and `get_forecast` calls.
8. The Travel Agent terminal shows cost lookups or event impact filtering.
9. The coordinator terminal clearly separates discovery and all three rounds.
