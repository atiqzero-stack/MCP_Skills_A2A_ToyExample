# MCP Skills (Prompts + Resources) — Step-by-Step Guide

This guide demonstrates all three MCP primitives working together:

| Primitive | What It Does | Example |
|---|---|---|
| **Tools** | Functions the LLM can call | `get_alerts`, `get_forecast` |
| **Resources** | Static data the server exposes | State codes, alert severity guide |
| **Prompts (Skills)** | Reusable expert prompt templates | `outdoor_event_readiness`, `severe_weather_briefing` |

> **Note:** This does NOT modify the existing `weather/` or `mcp-client/` directories. Everything is in `weather-skills/` and `skills-client/`.

---

## Prerequisites

- Python 3.10+
- `uv` installed (`curl -LsSf https://astral.sh/uv/install.sh | sh`)
- OpenRouter API key (get one at https://openrouter.ai/keys)

---

## Step 1: Set Up the Weather Skills Server

### 1.1 Navigate to the server directory

```bash
cd /path/to/MCP/weather-skills
```

### 1.2 Create and activate virtual environment

```bash
uv venv
source .venv/bin/activate
```

### 1.3 Install dependencies

```bash
uv add "mcp[cli]<2" httpx
```

### 1.4 Test that the server starts

```bash
uv run weather_server.py
```

- The server uses **stdio transport**, so it will hang waiting for input — this is expected.
- Press `Ctrl+C` to stop.
- No error messages = success.

---

## Step 2: Set Up the Skills Client

### 2.1 Navigate to the client directory

```bash
cd /path/to/MCP/skills-client
```

### 2.2 Create and activate virtual environment

```bash
uv venv
source .venv/bin/activate
```

### 2.3 Install dependencies

```bash
uv add "mcp<2" openai python-dotenv
```

### 2.4 Configure your OpenRouter API key

Copy the example and add your key:

```bash
cp .env.example .env
```

Edit `.env`:

```
OPENROUTER_API_KEY=sk-or-xxxxxxxxxxxxxxxxxxxxxxxx
```

---

## Step 3: Connect and Verify Discovery

### 3.1 Run the client pointing to the weather-skills server

```bash
cd /path/to/MCP/skills-client
source .venv/bin/activate
uv run client.py /absolute/path/to/MCP/weather-skills/weather_server.py
```

### 3.2 Verify all three primitives are discovered

You should see:

```
--- Connected to MCP Server ---
  Tools:     ['get_alerts', 'get_forecast']
  Resources: ['weather://state-codes', 'weather://alert-severity-guide']
  Skills:    ['outdoor_event_readiness', 'severe_weather_briefing', 'multi_day_trip_planner']
-------------------------------

MCP Skills Client Started!
Commands:
  /tools               List available tools
  /resources           List available resources
  /resource <uri>      Read a specific resource
  /skills              List available skills (prompts)
  /skill <name>        Invoke a skill interactively
  quit                 Exit
```

This is the key moment: the client dynamically discovered **tools, resources, and skills** from the server — all via MCP.

---

## Step 4: Explore Resources

Resources are static data the server exposes. The LLM (or user) can read them.

### 4.1 List resources

```
Query: /resources
```

Expected output:

```
Available Resources:
  - weather://state-codes
    JSON mapping of US two-letter state codes to full state names.
  - weather://alert-severity-guide
    Guide explaining NWS alert severity levels and recommended actions.
```

### 4.2 Read a resource

```
Query: /resource weather://state-codes
```

Expected: JSON mapping of all US state codes.

```
Query: /resource weather://alert-severity-guide
```

Expected: JSON with severity levels (Extreme, Severe, Moderate, Minor) and recommended actions.

---

## Step 5: Test Tools Directly (Free-Form Queries)

Without using skills, you can ask free-form questions and the LLM will use tools on its own:

```
Query: What are the weather alerts in California?
```

Expected: LLM calls `get_alerts` with state `CA` and summarizes the results.

```
Query: What's the forecast for New York City?
```

Expected: LLM calls `get_forecast` for NYC coordinates (~40.7128, -74.0060).

---

## Step 6: Invoke Skills (The Main Demo)

Skills are server-provided prompt templates that give the LLM **expert-level instructions** on how to use the tools. This is where the power becomes visible.

### 6.1 List available skills

```
Query: /skills
```

Expected:

```
Available Skills (Prompts):
  - outdoor_event_readiness
    Assess whether an outdoor event is safe to hold given weather conditions.
    Arguments: location, date, event_type
  - severe_weather_briefing
    Generate a structured severe weather briefing for a US state.
    Arguments: state
  - multi_day_trip_planner
    Plan a multi-destination trip with weather-optimized scheduling.
    Arguments: destinations
```

### 6.2 Skill: Outdoor Event Readiness

```
Query: /skill outdoor_event_readiness
```

The client will prompt you for arguments:

```
Skill 'outdoor_event_readiness' requires the following arguments:
  location (required) : Austin, TX
  date (required) : this Saturday
  event_type (required) : outdoor wedding
```

Expected behavior:
1. LLM reads `weather://state-codes` resource for the state code
2. Calls `get_alerts` for TX
3. Calls `get_forecast` for Austin coordinates
4. Returns a structured **GO / CAUTION / NO-GO** recommendation
5. Includes a packing/preparation checklist

**Why this matters:** Without the skill, the LLM might just return raw weather data. With the skill, it follows an expert template to produce an actionable event assessment.

### 6.3 Skill: Severe Weather Briefing

```
Query: /skill severe_weather_briefing
```

Arguments:

```
  state (required) : FL
```

Expected behavior:
1. LLM reads `weather://alert-severity-guide` for severity definitions
2. Calls `get_alerts` for FL
3. Classifies alerts by severity
4. For any Warning-level alerts, calls `get_forecast` for affected areas
5. Returns a structured briefing with status, alert table, and recommended actions

### 6.4 Skill: Multi-Day Trip Planner

```
Query: /skill multi_day_trip_planner
```

Arguments:

```
  destinations (required) : Miami FL, Austin TX, Denver CO
```

Expected behavior:
1. Reads state codes resource
2. Calls `get_alerts` and `get_forecast` for each city (multiple tool calls)
3. Builds a comparison table
4. Recommends optimal visit order based on weather
5. Returns a day-by-day itinerary

---

## Step 7: Compare With vs Without Skills

This is the most important test for understanding the value of skills.

### Without a skill (free-form):

```
Query: Can I have an outdoor wedding in Austin TX this Saturday?
```

The LLM gets tools but no structured guidance. It may:
- Call only one tool (alerts or forecast, not both)
- Return a vague "looks fine" answer
- Miss the GO/CAUTION/NO-GO framework
- Skip the preparation checklist

### With a skill:

```
Query: /skill outdoor_event_readiness
  location: Austin, TX
  date: this Saturday
  event_type: outdoor wedding
```

The LLM follows the expert template and:
- Always checks both alerts AND forecast
- Evaluates temperature, precipitation, wind, and alerts
- Returns a clear GO/CAUTION/NO-GO decision
- Includes specific mitigations and a packing checklist

**The skill transforms the LLM from a generic assistant into a domain expert.**

---

## Architecture Overview

```
skills-client/client.py
  │
  │  MCP Protocol (stdio)
  │
  ▼
weather-skills/weather_server.py
  ├── Tools
  │   ├── get_alerts(state)       → NWS alerts API
  │   └── get_forecast(lat, lon)  → NWS forecast API
  ├── Resources
  │   ├── weather://state-codes          → state_codes.json
  │   └── weather://alert-severity-guide → severity definitions
  └── Prompts (Skills)
      ├── outdoor_event_readiness(location, date, event_type)
      ├── severe_weather_briefing(state)
      └── multi_day_trip_planner(destinations)
```

---

## Key Takeaway

| Without Skills | With Skills |
|---|---|
| LLM gets tools, figures out the rest | LLM gets tools + expert instructions |
| Inconsistent output structure | Consistent, structured output |
| May miss important steps | Follows a proven checklist |
| Generic responses | Domain-expert responses |

Skills don't replace tools — they **enrich** them. The server doesn't just say "here's what I can do" (tools), it says "here's the expert way to use what I can do" (skills). The client gets smarter just by connecting to the server.

---

## Troubleshooting

| Issue | Solution |
|---|---|
| `uv: command not found` | Run `export PATH="$HOME/.local/bin:$PATH"` or restart terminal |
| `ModuleNotFoundError` | Make sure venv is activated (`source .venv/bin/activate`) |
| `openai.AuthenticationError` | Check your `OPENROUTER_API_KEY` in `.env` |
| Server hangs with no output | Normal — stdio servers wait for client input |
| `FileNotFoundError` running client | Use the **absolute path** to `weather_server.py` |
| Skills list is empty | Ensure you're pointing to `weather_server.py`, not the old `weather/main.py` |
| Tool call fails with timeout | NWS API may be slow; try again or check your network |

---

## Project Structure

```
MCP/
├── Skill_steps.md            # Readme
├── weather-skills/           # NEW — Enhanced server with all 3 primitives
│   ├── weather_server.py     # Tools + Resources + Prompts
│   ├── state_codes.json      # Resource data file
│   └── pyproject.toml
└── skills-client/            # NEW — Client that discovers & uses skills
    ├── client.py             # Interactive client with /skill commands
    ├── .env.example          # Template for OpenRouter API key
    └── pyproject.toml
```
