# Travel Weather Comparator — Algorithm & Flow Design

## Objective

Extend the existing A2A multi-agent system with a **Travel Advisor Agent** that negotiates with the existing **Weather Agent** to recommend the best city for travel. The coordinator mediates between the two agents, resolving conflicts where weather and travel logistics disagree.

---

## Existing Components (Unchanged)

| Component | Location | Role |
|---|---|---|
| MCP Weather Server | `weather-skills/weather_server.py` | Exposes `get_alerts`, `get_forecast` via MCP |
| A2A Weather Agent | `a2a-event-planner/weather_agent.py` | Wraps MCP server, serves A2A on :5001 |
| A2A Protocol Types | `a2a-event-planner/a2a_protocol.py` | Shared Pydantic models for A2A |
| Venue Agent | `a2a-event-planner/venue_agent.py` | Unrelated to this flow, remains untouched |
| Event Coordinator | `a2a-event-planner/coordinator.py` | Unrelated to this flow, remains untouched |

---

## New Components

| Component | Location | Role |
|---|---|---|
| Travel Data | `a2a-event-planner/travel_data.json` | Mock flight, hotel, event, travel time data |
| Travel Advisor Agent | `a2a-event-planner/travel_agent.py` | A2A agent on :5003, serves travel/cost data |
| Travel Coordinator | `a2a-event-planner/travel_coordinator.py` | CLI orchestrator for travel comparison |
| Step-by-Step Guide | `Travel_steps.md` | Execution and testing guide |

---

## Architecture Diagram

```
User
  │
  │  "Compare Austin, Miami, Denver for a trip from NYC next week"
  ▼
Travel Coordinator (CLI + OpenRouter)
  │                              │
  │  A2A (HTTP :5001)            │  A2A (HTTP :5003)
  │  per-city weather tasks      │  single travel comparison task
  ▼                              ▼
Weather Agent                  Travel Advisor Agent
  │                              │
  │  MCP (stdio)                 │  Local file read
  ▼                              ▼
weather_server.py              travel_data.json
(get_alerts, get_forecast)     (flights, hotels, events)
```

---

## Data Design: travel_data.json

### Structure per city

```
{
  "city": string,
  "state": string,
  "flights": {
    "<origin_city>": <price_usd>,
    ...
  },
  "avg_hotel_per_night": number,
  "travel_time_hours": {
    "<origin_city>": <hours>,
    ...
  },
  "upcoming_events": [
    {
      "name": string,
      "date_range": string,
      "impact": "none" | "moderate" | "high",
      "description": string
    }
  ],
  "peak_season": boolean,
  "peak_season_surcharge_pct": number (0-100)
}
```

### Cities to include

Austin, Miami, Denver, New York, Los Angeles, Chicago, San Francisco, Seattle, Nashville, Phoenix

### Origin cities for flight/travel time data

New York, Los Angeles, Chicago, Dallas, Atlanta

This gives a matrix of ~10 destinations x ~5 origins = 50 flight price data points.

---

## Agent Card Design: Travel Advisor Agent

```
Name:        Travel Advisor Agent
URL:         http://localhost:5003
Description: Provides travel logistics data including flight costs,
             hotel prices, travel times, and upcoming events/festivals
             that may affect trip planning.

Skills:
  1. compare_travel_costs
     - Description: Compare flight, hotel, and total costs across cities
     - Tags: travel, cost, flights, hotels

  2. check_events_impact
     - Description: Check if upcoming events or festivals affect
       pricing or availability in target cities
     - Tags: events, festivals, pricing
```

---

## Algorithm Flow

### Phase 0: Startup

```
PRECONDITION:
  - Weather Agent is running on :5001
    (connected to weather-skills MCP server)
  - Travel Advisor Agent is running on :5003
    (loaded travel_data.json into memory)
  - Travel Coordinator is launched in a third terminal
```

### Phase 1: Discovery

```
TRAVEL COORDINATOR:
  1.1  Fetch Agent Card from Weather Agent
       GET http://localhost:5001/.well-known/agent.json
       → Store: weather agent name, skills, URL

  1.2  Fetch Agent Card from Travel Advisor Agent
       GET http://localhost:5003/.well-known/agent.json
       → Store: travel agent name, skills, URL

  1.3  Print discovered agents and their skills to terminal
```

### Phase 2: Parse User Query

```
INPUT: Raw user text
  Example: "Compare Austin, Miami, and Denver for a trip from NYC next week"

TRAVEL COORDINATOR → OpenRouter (openai/gpt-6-luna):
  System: "Extract travel comparison parameters from the user query.
           Return JSON with:
             cities: [{city, state}],
             origin: {city, state},
             travel_dates: string,
             preferences: string (budget, activities, etc.),
             trip_duration_days: number or null"

  2.1  Send user query to OpenRouter
  2.2  Parse JSON response
  2.3  Validate: at least 2 cities, origin city identified
  2.4  Print parsed parameters to terminal

OUTPUT: Structured parameters
  {
    "cities": [
      {"city": "Austin", "state": "TX"},
      {"city": "Miami", "state": "FL"},
      {"city": "Denver", "state": "CO"}
    ],
    "origin": {"city": "New York", "state": "NY"},
    "travel_dates": "next week",
    "trip_duration_days": 5
  }
```

### Phase 3: Round 1 — Initial Parallel Assessment

```
TRAVEL COORDINATOR sends tasks to BOTH agents in parallel:

  3.1  FOR EACH city in cities[] → Weather Agent (parallel via asyncio.gather):
       POST http://localhost:5001/a2a/tasks/send
       Message data:
         {
           "action": "assess_weather",
           "city": <city>,
           "state": <state>
         }

  3.2  ONE task → Travel Advisor Agent:
       POST http://localhost:5003/a2a/tasks/send
       Message data:
         {
           "action": "compare_travel_costs",
           "cities": [{"city": "Austin", "state": "TX"}, ...],
           "origin": "New York",
           "trip_duration_days": 5
         }

  All tasks sent simultaneously (asyncio.gather across all tasks).

WEATHER AGENT (for each city):
  3.3  Parse city + state from task
  3.4  Resolve latitude/longitude from city coords lookup
  3.5  Call MCP tool: get_alerts(state)
  3.6  Call MCP tool: get_forecast(latitude, longitude)
  3.7  Run rule-based assessment:
         - Check temperature range (40-95F comfortable)
         - Check precipitation keywords
         - Check wind speed (>25mph concern)
         - Check active alerts
  3.8  Return structured response:
         {
           "city": "Austin",
           "recommendation": "CAUTION",
           "concerns": ["High temperature: 102F"],
           "high_temp": 102,
           "low_temp": 78,
           "has_precipitation": false,
           "has_high_wind": false,
           "has_active_alerts": true
         }

TRAVEL ADVISOR AGENT:
  3.9   Parse cities[] and origin from task
  3.10  FOR EACH city in cities[]:
          - Look up flight cost from origin
          - Look up hotel avg per night
          - Calculate total estimated cost:
              flight + (hotel * trip_duration_days)
          - Look up travel time from origin
          - Check upcoming events for date overlap
          - Flag if peak season (apply surcharge)
  3.11  Return structured response:
          {
            "comparisons": [
              {
                "city": "Austin",
                "flight_cost": 280,
                "hotel_per_night": 150,
                "total_estimated": 1030,
                "travel_time_hours": 3.5,
                "events": [{"name": "SXSW", "impact": "high"}],
                "peak_season": false,
                "cost_rank": 2
              },
              ...
            ],
            "cheapest": "Denver",
            "most_expensive": "Miami"
          }

TRAVEL COORDINATOR collects all responses:
  3.12  Gather weather results (one per city)
  3.13  Gather travel result (one response with all cities)
  3.14  Print Round 1 summary to terminal:
          Weather: city-by-city recommendation
          Travel:  cost comparison table
```

### Phase 4: Round 2 — Conflict Detection & Resolution

```
TRAVEL COORDINATOR → OpenRouter (openai/gpt-6-luna):
  System: "Analyze weather and travel data for these cities.
           Identify conflicts where:
             - Best weather city is also most expensive
             - Cheapest city has weather concerns
             - Events/festivals are inflating prices
             - Weather is unsafe (NO-GO) for any city
           Return JSON:
             has_conflicts: boolean,
             conflicts: [description strings],
             cities_to_eliminate: [city names with NO-GO weather],
             best_weather_city: string,
             best_value_city: string,
             suggested_compromise: string or null,
             adjustments_needed: {
               ask_weather: {action, cities, params} or null,
               ask_travel: {action, cities, params} or null
             }"

  4.1  Send weather results + travel results to OpenRouter
  4.2  Parse conflict analysis

IF no conflicts:
  4.3  Skip to Phase 5 (both agents agree on same city)

IF conflicts detected:
  4.4  Print conflicts to terminal

  4.5  IF cities need elimination (NO-GO weather):
         Remove those cities from consideration
         → Send updated task to Travel Agent:
           "Recalculate costs excluding <eliminated cities>"

  4.6  IF best-weather city != best-value city:
         → Send task to Travel Agent:
           {
             "action": "check_events_impact",
             "city": <best_weather_city>,
             "travel_dates": "next week"
           }
           Purpose: check if best-weather city has hidden cost spikes

         → Send task to Weather Agent:
           {
             "action": "assess_weather",
             "city": <best_value_city>,
             "time_preference": "morning"  (or other mitigation)
           }
           Purpose: check if cheapest city's weather improves
                    with a time/activity adjustment

  4.7  Collect adjusted responses
  4.8  Print Round 2 results to terminal:
         - Which cities eliminated
         - Adjusted weather assessment
         - Adjusted cost analysis
         - Whether conflict is resolved
```

### Phase 5: Round 3 — Final Synthesis

```
TRAVEL COORDINATOR → OpenRouter (openai/gpt-6-luna):
  System: "You are a travel advisor. Based on the multi-agent
           negotiation data, produce a final travel recommendation.

           Format:
           ## Travel Recommendation: Best City for [Trip Purpose]

           ### Winner: [City]
           Why this city was selected (weather + cost + logistics)

           ### Comparison Table
           | City | Weather | Temp | Alerts | Flight | Hotel/Night | Total Cost | Travel Time | Events |

           ### City-by-City Breakdown
           For each city: weather summary, cost summary, pros/cons

           ### Eliminated Cities
           Cities removed and why (if any)

           ### Negotiation Summary
           How the agents disagreed and what changed between rounds

           ### Packing & Travel Tips
           Weather-appropriate packing list for the winning city
           Best days for outdoor activities
           Any events to be aware of"

  5.1  Compile all data:
         - Parsed user query
         - Round 1: initial weather per city + travel costs
         - Round 2: conflict analysis + adjusted responses
  5.2  Send to OpenRouter for synthesis
  5.3  Print final recommendation to terminal
```

---

## Negotiation Scenarios

### Scenario A: Agreement (No Conflict)

```
User: "Compare Denver and Austin from Chicago"

Round 1:
  Weather:  Denver → GO (72F, clear), Austin → GO (85F, clear)
  Travel:   Denver $190 flight, Austin $190 flight, similar hotels

Round 2:
  No conflicts — both cities are good weather and similar cost.

Round 3:
  Winner: Denver (slightly better temperature for outdoor activities)
```

### Scenario B: Weather vs Cost Conflict

```
User: "Compare Miami, Denver, Austin from NYC"

Round 1:
  Weather:  Denver → GO (best), Austin → CAUTION (hot), Miami → CAUTION (storms)
  Travel:   Miami $180 (cheapest), Denver $250, Austin $280

Round 2:
  CONFLICT: Best weather (Denver) is not cheapest (Miami).
  Cheapest (Miami) has storm risk.

  → Ask Travel Agent: events in Denver? → "No events, no surcharge"
  → Ask Weather Agent: Miami morning weather? → "Mornings OK before afternoon storms"

Round 3:
  Winner: Denver
  Reasoning: Best weather, moderate cost ($250 flight + $130 hotel),
  no events inflating prices. Miami cheaper but storm risk.
  Austin too hot. Denver wins on weather-cost balance.
```

### Scenario C: Event-Driven Price Spike

```
User: "Compare Austin and Nashville from LA, mid-March"

Round 1:
  Weather:  Austin → GO, Nashville → GO
  Travel:   Austin $220 flight, Nashville $200 flight
            BUT Austin has SXSW → hotel prices 2x normal

Round 2:
  CONFLICT: Austin weather is fine but SXSW inflates total cost.

  → Travel Agent recalculates with event surcharge:
    Austin total: $220 + ($300 * 5 days) = $1720
    Nashville total: $200 + ($140 * 5 days) = $900

Round 3:
  Winner: Nashville
  Reasoning: Similar weather, but Austin's SXSW drives costs
  nearly 2x. Nashville is better value with comparable conditions.
```

### Scenario D: Elimination

```
User: "Compare Miami, Houston, Denver from Chicago"

Round 1:
  Weather:  Miami → CAUTION (hurricane watch), Houston → CAUTION (flooding),
            Denver → GO
  Travel:   Houston cheapest, Miami moderate, Denver most expensive

Round 2:
  CONFLICT: Two cities have severe weather.
  → Eliminate Houston (flooding = NO-GO for travel)
  → Ask Weather Agent: Miami hurricane watch severity?
    → "Watch only, not Warning. Possible but not imminent."

Round 3:
  Winner: Denver (safe weather, no alerts)
  Runner-up: Miami (proceed with caution, monitor alerts)
  Eliminated: Houston (active flooding risk)
```

---

## Travel Advisor Agent Internal Logic

### Action: compare_travel_costs

```
INPUT:  cities[], origin, trip_duration_days
STEPS:
  1. For each city, look up in travel_data.json:
     - flight cost from origin
     - hotel per night
     - travel time from origin
     - peak season flag
  2. If peak season, apply surcharge percentage to hotel
  3. Calculate total = flight + (hotel * duration)
  4. Check upcoming events for each city
  5. Rank cities by total cost (ascending)
  6. Return comparison with rankings
OUTPUT: structured comparison per city + cheapest/most expensive
```

### Action: check_events_impact

```
INPUT:  city, travel_dates
STEPS:
  1. Look up city in travel_data.json
  2. Check upcoming_events[] for date overlap with travel_dates
  3. For each overlapping event:
     - Report event name, impact level
     - If impact = "high": flag hotel price inflation
     - If impact = "moderate": flag possible crowding
  4. Return events list with impact assessment
OUTPUT: events affecting the city + pricing impact
```

---

## Data Flow Summary

```
Phase 1: Discovery
  Coordinator ──GET──→ Weather Agent Card
  Coordinator ──GET──→ Travel Agent Card

Phase 2: Parse
  User input ──→ OpenRouter LLM ──→ Structured parameters

Phase 3: Round 1 (parallel)
  Coordinator ──POST──→ Weather Agent (Austin)  ─MCP─→ get_alerts, get_forecast
  Coordinator ──POST──→ Weather Agent (Miami)   ─MCP─→ get_alerts, get_forecast
  Coordinator ──POST──→ Weather Agent (Denver)  ─MCP─→ get_alerts, get_forecast
  Coordinator ──POST──→ Travel Agent (all cities)     → travel_data.json lookup

Phase 4: Round 2 (conditional, sequential)
  All responses ──→ OpenRouter LLM conflict detection
  IF conflict:
    Coordinator ──POST──→ Travel Agent (adjusted)
    Coordinator ──POST──→ Weather Agent (adjusted)

Phase 5: Round 3
  All data ──→ OpenRouter LLM synthesis ──→ Final recommendation
```

---

## Terminal Layout

```
Terminal 1:  Weather Agent (:5001)     ← already running from event planner demo
Terminal 2:  Travel Advisor Agent (:5003)  ← new
Terminal 3:  Travel Coordinator            ← new (interactive CLI)
```

Note: The Venue Agent (:5002) is NOT needed for this flow. It can remain stopped.

---

## Success Criteria

1. Coordinator discovers both agents via Agent Cards
2. Round 1 produces per-city weather assessments + travel cost comparison
3. Round 2 detects at least one conflict scenario and resolves it
4. Round 3 produces a complete recommendation with comparison table
5. Weather Agent terminal shows MCP tool calls (get_alerts, get_forecast) for each city
6. Travel Agent terminal shows data lookups and filtering
7. Coordinator terminal shows the full negotiation flow with clear round demarcation
