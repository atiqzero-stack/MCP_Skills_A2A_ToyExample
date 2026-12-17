# A2A Multi-Agent Negotiation — Step-by-Step Guide

This Demo demonstrates the **A2A (Agent-to-Agent) protocol** for multi-agent negotiation, built on top of the existing MCP weather server.

## What We cover in this Demo

| Concept | How It's Shown |
|---|---|
| **Agent Discovery** | Coordinator fetches Agent Cards from `/.well-known/agent.json` |
| **Task Delegation** | Coordinator sends structured tasks to specialized agents |
| **Parallel Execution** | Weather + Venue agents queried simultaneously |
| **Conflict Detection** | LLM analyzes mismatches between agent responses |
| **Negotiation** | Coordinator sends adjusted tasks with new constraints |
| **Consensus** | Agents re-evaluate and coordinator synthesizes final plan |
| **MCP + A2A Together** | Weather Agent uses MCP internally, A2A externally |

## Architecture

```
User
  │
  ▼
Coordinator (CLI + OpenRouter)
  │                          │
  │ A2A (HTTP :5001)         │ A2A (HTTP :5002)
  ▼                          ▼
Weather Agent              Venue Agent
  │                          │
  │ MCP (stdio)              │ local JSON
  ▼                          ▼
weather_server.py          venue_data.json
(existing, untouched)
```

## Negotiation Flow (3 Rounds)

```
ROUND 1: Initial Assessment
  Coordinator → Weather Agent: "Assess weather for Austin, TX"
  Coordinator → Venue Agent:   "Find outdoor venues in Austin, TX"
  (parallel)

ROUND 2: Conflict Resolution
  Weather says: "CAUTION — 102F, heat advisory"
  Coordinator detects conflict → asks Venue Agent:
    "Re-evaluate: require covered venues, prefer evening"
  Coordinator asks Weather Agent:
    "Re-assess for evening time slot"

ROUND 3: Synthesis
  Weather (adjusted): "GO — evening temps acceptable"
  Venue (adjusted): "3 covered evening venues found"
  Coordinator → User: complete event plan with venue, timing, checklist
```

---

## Prerequisites

- Python 3.10+
- `uv` installed
- OpenRouter API key (get one at https://openrouter.ai/keys)
- The `weather-skills/` server from the Skills demo

---

## Step 1: Set Up the A2A Event Planner

### 1.1 Navigate to the directory

```bash
cd /path/to/MCP/a2a-event-planner
```

### 1.2 Create and activate virtual environment

```bash
uv venv
source .venv/bin/activate
```

### 1.3 Install dependencies

```bash
uv add fastapi uvicorn httpx "mcp<2" openai python-dotenv
```

### 1.4 Configure OpenRouter API key

```bash
cp .env.example .env
```

Edit `.env` with your actual key:

```
OPENROUTER_API_KEY=sk-or-xxxxxxxxxxxxxxxxxxxxxxxx
```

### 1.5 Ensure weather-skills server exists

The Weather Agent connects to the existing MCP server. Make sure it's set up:

```bash
cd /path/to/MCP/weather-skills
uv venv
source .venv/bin/activate
uv add "mcp[cli]<2" httpx
cd /path/to/MCP/a2a-event-planner
```

---

## Step 2: Start the Agents (3 Terminals)

You need **three separate terminal windows**. Each must be in the `a2a-event-planner` directory with the venv activated.

### Terminal 1 — Weather Agent (port 5001)

```bash
cd /path/to/MCP/a2a-event-planner
source .venv/bin/activate
uv run weather_agent.py /absolute/path/to/MCP/weather-skills/weather_server.py
```

Expected output:

```
Weather Agent starting...
  Connecting to MCP server: /path/to/weather-skills/weather_server.py
  MCP connected — tools: ['get_alerts', 'get_forecast']
  Weather Agent ready on http://localhost:5001
INFO:     Uvicorn running on http://0.0.0.0:5001
```

### Terminal 2 — Venue Agent (port 5002)

```bash
cd /path/to/MCP/a2a-event-planner
source .venv/bin/activate
uv run venue_agent.py
```

Expected output:

```
Venue Agent starting...
  Loaded 10 venues from venue_data.json
  Venue Agent ready on http://localhost:5002
INFO:     Uvicorn running on http://0.0.0.0:5002
```

### Terminal 3 — Coordinator (interactive CLI)

```bash
cd /path/to/MCP/a2a-event-planner
source .venv/bin/activate
uv run coordinator.py
```

Expected output:

```
╔══════════════════════════════════════════╗
║     A2A Event Planner — Coordinator      ║
╠══════════════════════════════════════════╣
║  Agents expected:                        ║
║    Weather Agent → localhost:5001         ║
║    Venue Agent   → localhost:5002         ║
╚══════════════════════════════════════════╝

Type your event planning query, or 'quit' to exit.
Example: Plan an outdoor wedding in Austin TX this Saturday

Query:
```

---

## Step 3: Test Agent Discovery

Before running a full negotiation, verify the agents are discoverable. In a separate terminal:

```bash
curl http://localhost:5001/.well-known/agent.json | python -m json.tool
curl http://localhost:5002/.well-known/agent.json | python -m json.tool
```

You should see Agent Cards with name, description, skills, and capabilities for each agent.

---

## Step 4: Run the Negotiation

### 4.1 Basic outdoor event query

In the Coordinator terminal:

```
Query: Plan an outdoor wedding in Austin TX this Saturday
```

Watch all three terminals. You'll see:

**Terminal 3 (Coordinator):**

```
╔══════════════════════════════════════════╗
║       A2A MULTI-AGENT NEGOTIATION        ║
╚══════════════════════════════════════════╝

[Discovery] Contacting agents...
  Weather Agent: Weather Agent — 1 skill(s)
  Venue Agent:   Venue Agent — 2 skill(s)

[Parse] Extracting event parameters...
  City:       Austin
  State:      TX
  Date:       this Saturday
  Event:      outdoor wedding
  Guests:     not specified
  Time pref:  any

┌──────────────────────────────────────────┐
│        ROUND 1: Initial Assessment       │
└──────────────────────────────────────────┘
  Sending tasks to both agents in parallel...
  Weather Agent: CAUTION
    - High temperature: 102F — heat risk
    - Active weather alerts — check details
  Venue Agent:   5 venue(s) found
    - Zilker Park Pavilion (outdoor, open)
    - Barton Creek Covered Terrace (outdoor, covered)
    - Lady Bird Lake Sunset Deck (outdoor, open)

┌──────────────────────────────────────────┐
│      ROUND 2: Conflict Resolution        │
└──────────────────────────────────────────┘
  Analyzing for conflicts...
  CONFLICTS DETECTED:
    - High afternoon temperature (102F) unsafe for outdoor wedding
    - Active heat advisory
  Resolution: Shift to evening time slot and require covered venues
  Sending adjusted tasks...
  Weather Agent (adjusted): GO
  Venue Agent (adjusted):   3 venue(s)
    Adjusted with constraints: time=evening, covered/shaded required
    - The Driskill Courtyard (hybrid, score=5)
    - Barton Creek Covered Terrace (outdoor, score=4)
    - Lady Bird Lake Sunset Deck (outdoor, score=0)

┌──────────────────────────────────────────┐
│        ROUND 3: Final Synthesis          │
└──────────────────────────────────────────┘
  Generating final event plan...

==================================================
## Event Plan: Outdoor Wedding in Austin, TX
### Decision: GO (with adjustments)
### Recommended Venue
  - The Driskill Courtyard — covered terrace with indoor ballroom
    backup, evening availability, highest match score
### Timing
  - Evening slot (after 6 PM) — avoids 102F afternoon heat
### Weather Summary
  - Afternoon high: 102F (heat advisory active)
  - Evening: temperatures drop to mid-80s, acceptable
  - No precipitation in forecast
### Preparation Checklist
  - [ ] Book The Driskill Courtyard evening slot
  - [ ] Arrange hydration stations (water, electrolytes)
  - [ ] Confirm indoor ballroom is available as backup
  - [ ] Set up fans/misting for guest comfort
  - [ ] Monitor weather alerts 24h before event
### Negotiation Summary
  Round 1: Weather flagged 102F heat and active advisory (CAUTION).
  Round 2: Venues re-filtered for covered + evening. Weather confirmed
  evening temps acceptable. Conflict resolved through time shift.
==================================================
```

**Terminal 1 (Weather Agent)** shows MCP tool calls:

```
  Task abc12345... | get_alerts(state=TX)
  Task abc12345... | get_forecast(lat=30.2672, lon=-97.7431)
  Task abc12345... | recommendation=CAUTION
  Task def67890... | get_alerts(state=TX)
  Task def67890... | get_forecast(lat=30.2672, lon=-97.7431)
  Task def67890... | recommendation=GO
```

**Terminal 2 (Venue Agent)** shows venue filtering:

```
  Task abc12345... | action=find_venues city=Austin time=any covered=False
  Task abc12345... | found 5 venues
  Task def67890... | action=adjust_venues city=Austin time=evening covered=True
  Task def67890... | found 3 venues
```

### 4.2 Try more queries

```
Query: Outdoor concert in Miami FL for 150 guests
```

```
Query: Birthday party in Denver CO next weekend, afternoon preferred
```

```
Query: Corporate team building in New York NY, need space for 100 people
```

### 4.3 Exit

```
Query: quit
```

Then `Ctrl+C` in terminals 1 and 2 to stop the agents.

---

## Step 5: The Key Steps

### Agent Discovery (A2A)

The coordinator doesn't hardcode agent capabilities. It fetches Agent Cards:

```python
weather_card = await self.a2a.discover("weather", "http://localhost:5001")
# → Reads /.well-known/agent.json
# → Knows: "this agent can assess weather for outdoor events"
```

### MCP Inside A2A

The Weather Agent is an A2A agent externally, but internally it's an MCP client:

```
HTTP request (A2A)          MCP tool call (stdio)
Coordinator ──────────→ Weather Agent ──────────→ weather_server.py
                            │
                            ├── get_alerts("TX")
                            └── get_forecast(30.27, -97.74)
```

The Coordinator never communiate with MCP directly. It only speaks A2A. The Weather Agent **bridges** the two protocols.

### Negotiation (the A2A differentiator)

This is impossible with MCP alone:

```
Round 1: Weather says CAUTION → Venue doesn't know about this
Round 2: Coordinator relays weather concerns → Venue adjusts filters
         Coordinator asks weather to re-evaluate evening → Weather says GO
Round 3: Both agents agree → Coordinator synthesizes plan
```

The agents didn't just return data — they **negotiated** through the coordinator until both assessments were compatible.

---

## How MCP and A2A Work Together

| Layer | Protocol | What It Does |
|---|---|---|
| Tool access | **MCP** | Weather Agent calls `get_alerts`, `get_forecast` on the MCP server |
| Agent communication | **A2A** | Coordinator sends tasks to Weather + Venue agents |
| Negotiation | **A2A** | Coordinator detects conflicts, sends adjusted tasks, reaches consensus |
| Reasoning | **OpenRouter (`openai/gpt-6-luna`)** | Coordinator uses LLM for parsing, conflict detection, synthesis |

MCP provides the **capabilities**. A2A provides the **collaboration**. Neither replaces the other.

---

## Troubleshooting

| Issue | Solution |
|---|---|
| `Connection refused` on :5001 or :5002 | Make sure both agents are running first |
| `ModuleNotFoundError: a2a_protocol` | Run from the `a2a-event-planner/` directory |
| Weather Agent fails to connect to MCP | Check the absolute path to `weather_server.py` |
| OpenRouter errors | Verify `.env` has a valid `OPENROUTER_API_KEY` |
| `Address already in use` | Kill existing processes on ports 5001/5002: `lsof -ti:5001 \| xargs kill` |
| Venue Agent returns 0 venues | Check the city name matches `venue_data.json` (Austin, Miami, Denver, New York) |

---

## Project Structure

```
MCP/
├── A2A_steps.md                  # This guide
├── a2a-event-planner/            # NEW — A2A multi-agent negotiation
│   ├── a2a_protocol.py           # A2A types (AgentCard, Task, Message)
│   ├── weather_agent.py          # A2A agent wrapping MCP weather server
│   ├── venue_agent.py            # A2A agent with venue data
│   ├── coordinator.py            # Orchestrator with negotiation loop
│   ├── venue_data.json           # Mock venue database
│   ├── .env.example              # OpenRouter key template
│   └── pyproject.toml
├── weather-skills/               # MCP server (used by weather agent)
│   ├── weather_server.py
│   ├── state_codes.json
│   └── pyproject.toml

```
