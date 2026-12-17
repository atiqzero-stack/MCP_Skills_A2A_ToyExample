# MCP Server & Client Setup Guide

## Prerequisites
- Python 3.10+
- macOS/Linux terminal
- OpenRouter API key (get one at https://openrouter.ai/keys)

---

## Step 1: Install uv (Python Package Manager)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Restart your terminal (or run below) so `uv` is on your PATH:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

Verify installation:

```bash
uv --version
```

Expected output (version may vary):
```
uv 0.10.7 (08ab1a344 2026-02-27)
```

---

## Step 2: Set Up the MCP Weather Server

### 2.1 Initialize the project

```bash
cd /path/to/MCP

uv init weather
cd weather
```

### 2.2 Create and activate virtual environment

```bash
uv venv
source .venv/bin/activate
```

### 2.3 Install dependencies

```bash
uv add "mcp[cli]<2" httpx
```

The server file `weather.py` is already created with two tools:
- `get_alerts` — fetches weather alerts for a US state
- `get_forecast` — fetches weather forecast for a lat/long location

### 2.4 Test the server starts without errors

First, make sure you are in the `weather/` directory with the venv activated:

```bash
cd /path/to/MCP/weather
source .venv/bin/activate
```

Then run:

```bash
uv run weather.py
```

- The server uses **stdio transport**, so it will hang waiting for input — this is **expected behavior**.
- Press `Ctrl+C` to stop it.
- If you see **no error messages** (no tracebacks, no import errors), the server is working correctly.
- A clean start with no output means success.

---

## Step 3: Set Up the MCP Client

### 3.1 Initialize the project

```bash
cd /path/to/MCP

uv init mcp-client
cd mcp-client
```

### 3.2 Create and activate virtual environment

```bash
uv venv
source .venv/bin/activate
```

### 3.3 Install dependencies

```bash
uv add "mcp<2" openai python-dotenv
```

### 3.4 Configure your OpenRouter API key

```bash
cp .env.example .env
```

Edit `.env` with your actual key:

```
OPENROUTER_API_KEY=sk-or-xxxxxxxxxxxxxxxxxxxxxxxx
```

Replace with your actual OpenRouter API key.

---

## Step 4: Test the MCP Client Connected to the Server

### 4.1 Navigate to client directory and activate venv

```bash
cd /path/to/MCP/mcp-client
source .venv/bin/activate
```

### 4.2 Run the client pointing to the weather server

```bash
uv run client.py /absolute/path/to/MCP/weather/weather.py
```

Example with full path:

```bash
uv run client.py /Users/sayan.maity/Downloads/Sayan/IK/EM-AgenticAI-Curriculum/Code/MCP/weather/weather.py
```

### 4.3 Verify successful connection

You should see this output:

```
Connected to server with tools: ['get_alerts', 'get_forecast']

MCP Client Started!
Type your queries or 'quit' to exit.

Query:
```

If you see the two tools listed (`get_alerts`, `get_forecast`), the client has successfully connected to the server via MCP.

### 4.4 Test with sample queries

Try these one at a time at the `Query:` prompt:

```
What are the weather alerts in California?
```

Expected: The client calls `get_alerts` with state `CA` and returns active weather alerts.

```
What's the forecast for latitude 40.7128, longitude -74.0060?
```

Expected: The client calls `get_forecast` for New York City coordinates and returns the 5-period forecast.

```
Are there any weather alerts in Texas?
```

Expected: The client calls `get_alerts` with state `TX`.

### 4.5 Exit the client

```
quit
```

---

## Troubleshooting

| Issue | Solution |
|---|---|
| `uv: command not found` | Run `export PATH="$HOME/.local/bin:$PATH"` or restart terminal |
| `ModuleNotFoundError` | Make sure venv is activated (`source .venv/bin/activate`) |
| `openai.AuthenticationError` | Check your `OPENROUTER_API_KEY` in `.env` is correct |
| Server hangs with no output | This is normal — stdio servers wait for client input |
| `FileNotFoundError` when running client | Use the **absolute path** to `weather.py` |
| `Connection refused` | Ensure the path to the server script is correct |

---

## Project Structure

```
MCP/
├── steps.md              # This setup guide
├── weather/              # MCP Server
│   ├── weather.py        # Server with get_alerts & get_forecast tools
│   ├── pyproject.toml
│   ├── uv.lock
│   └── .venv/
└── mcp-client/           # MCP Client
    ├── client.py          # Interactive chat client using gpt-6-luna (via OpenRouter) + MCP
    ├── .env               # OpenRouter API key (OPENROUTER_API_KEY=sk-or-...)
    ├── pyproject.toml
    ├── uv.lock
    └── .venv/
```
