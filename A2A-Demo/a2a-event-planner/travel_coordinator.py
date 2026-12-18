"""
Travel Coordinator - discovers travel and weather agents and negotiates a
weather-and-cost-aware recommendation through the A2A protocol.

Usage:
    uv run travel_coordinator.py
"""

import asyncio
import json
import os
from typing import Any

import httpx
from dotenv import load_dotenv
from openai import OpenAI

from a2a_protocol import (
    AgentCard,
    TaskSendRequest,
    TaskSendResponse,
    DataPart,
    make_user_message,
)

# Load local environment configuration, particularly the OpenRouter API key.
load_dotenv()

# Base URLs for the two agents participating in travel comparison.
AGENT_URLS = {
    "weather": "http://localhost:5001",
    "travel": "http://localhost:5003",
}


class A2AClient:
    """Small async HTTP client for discovering agents and sending A2A tasks."""

    def __init__(self) -> None:
        """Create a reusable HTTP connection pool and an Agent Card registry."""
        # Reuse one async HTTP client for discovery and task requests.
        self.http = httpx.AsyncClient(timeout=60.0)
        # Store discovered cards for this client session.
        self.agents: dict[str, AgentCard] = {}

    async def discover(self, name: str, base_url: str) -> AgentCard:
        """Fetch, validate, and cache an agent's well-known Agent Card.

        Args:
            name: Local key used to identify this agent in the registry.
            base_url: Agent root URL, such as ``http://localhost:5001``.

        Returns:
            The parsed Agent Card containing the agent's identity and skills.

        Raises:
            httpx.HTTPStatusError: If the discovery endpoint returns an error.
        """
        # Fetch the standard A2A discovery document and fail on HTTP errors.
        response = await self.http.get(f"{base_url}/.well-known/agent.json")
        response.raise_for_status()
        # Parse into the shared protocol model and retain for later inspection.
        card = AgentCard(**response.json())
        self.agents[name] = card
        return card

    async def send_task(
        self,
        name: str,
        data: dict[str, Any],
        text: str = "",
    ) -> TaskSendResponse:
        """Send structured task data to an agent and parse its response.

        Args:
            name: Key in ``AGENT_URLS`` identifying the target agent.
            data: Structured action and parameters for the agent to execute.
            text: Optional human-readable message to include with the data.

        Returns:
            The validated response, including status and response messages.
        """
        # Wrap the optional text and structured payload in a protocol Message.
        message = make_user_message(text=text, data=data)
        request = TaskSendRequest(message=message)
        # POST the A2A request to the target agent's task endpoint.
        response = await self.http.post(
            f"{AGENT_URLS[name]}/a2a/tasks/send",
            json=request.model_dump(),
        )
        response.raise_for_status()
        return TaskSendResponse(**response.json())

    async def close(self) -> None:
        """Close the shared HTTP client and release its network resources."""
        await self.http.aclose()


def _extract_data(response: TaskSendResponse) -> dict[str, Any]:
    """Merge structured data parts from all messages in an agent response.

    Args:
        response: A parsed A2A task response.

    Returns:
        One dictionary containing the keys from every DataPart encountered.
    """
    # Agent messages can contain multiple parts; combine structured data parts
    # into one dictionary for the coordinator's workflow.
    result: dict[str, Any] = {}
    for message in response.messages:
        for part in message.parts:
            if isinstance(part, DataPart):
                result.update(part.data)
    return result


def _parse_json(raw: str) -> dict[str, Any]:
    """Parse an LLM JSON response, allowing optional Markdown code fences.

    Args:
        raw: Text returned by the LLM.

    Returns:
        The decoded JSON object.

    Raises:
        json.JSONDecodeError: If the remaining response is not valid JSON.
    """
    # Remove surrounding whitespace, then strip a common fenced-code wrapper.
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1]
    if raw.endswith("```"):
        raw = raw.rsplit("```", 1)[0]
    return json.loads(raw.strip())


class TravelCoordinator:
    """Coordinate discovery, travel assessments, conflict handling, and synthesis."""

    def __init__(self) -> None:
        """Create the A2A client and OpenRouter-compatible LLM client."""
        # A2A client communicates with the weather and travel agents.
        self.a2a = A2AClient()
        # OpenRouter accepts the OpenAI SDK request format at this API endpoint.
        self.openai = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=os.getenv("OPENROUTER_API_KEY"),
        )

    def _llm(self, system: str, user: str) -> str:
        """Send instructions and input text to the configured chat model.

        Args:
            system: Instructions describing the task and desired output.
            user: Query or serialized data for the model to process.

        Returns:
            The model's text content, or an empty string if none is returned.
        """
        # Make one chat-completion request; callers parse or display its result.
        response = self.openai.chat.completions.create(
            model="openai/gpt-6-luna",
            max_tokens=2000,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        return response.choices[0].message.content or ""

    def parse_query(self, user_input: str) -> dict[str, Any]:
        """Extract and validate destinations and trip details from user text.

        Args:
            user_input: Natural-language trip comparison request.

        Returns:
            Normalized query data, including city names and uppercase state codes.

        Raises:
            ValueError: If fewer than two destinations or no origin is identified.
        """
        # Ask the model for predictable JSON instead of free-form extracted text.
        raw = self._llm(
            system=(
                "Extract travel comparison parameters from the user query. "
                "Return ONLY valid JSON with these fields:\n"
                '  "cities": [{"city": string, "state": string}],\n'
                '  "origin": {"city": string, "state": string},\n'
                '  "travel_dates": string,\n'
                '  "preferences": string,\n'
                '  "trip_duration_days": number or null\n'
                "Use 2-letter state codes. Identify at least two destination "
                "cities and an origin city."
            ),
            user=user_input,
        )
        # Decode the model result and validate required fields before agent calls.
        parsed = _parse_json(raw)
        cities = parsed.get("cities")
        origin = parsed.get("origin")
        if not isinstance(cities, list) or len(cities) < 2:
            raise ValueError("The query must identify at least two destination cities.")
        if not isinstance(origin, dict) or not origin.get("city"):
            raise ValueError("The query must identify an origin city.")

        # Normalize city/state values so downstream A2A tasks are consistent.
        parsed["cities"] = [
            {
                "city": str(city["city"]).strip(),
                "state": str(city.get("state", "")).strip().upper(),
            }
            for city in cities
            if isinstance(city, dict) and city.get("city")
        ]
        parsed["origin"] = {
            "city": str(origin["city"]).strip(),
            "state": str(origin.get("state", "")).strip().upper(),
        }
        if len(parsed["cities"]) < 2:
            raise ValueError("The query must identify at least two valid destination cities.")
        return parsed

    def detect_conflicts(
        self,
        weather_results: dict[str, dict[str, Any]],
        travel_result: dict[str, Any],
        parsed: dict[str, Any],
    ) -> dict[str, Any]:
        """Use the LLM to identify safety/value conflicts in agent results.

        Args:
            weather_results: Initial weather response keyed by destination.
            travel_result: Initial cost comparison from the Travel Advisor Agent.
            parsed: Normalized trip details from ``parse_query``.

        Returns:
            Conflict information, cities to eliminate, and proposed follow-ups.
        """
        # Ask for structured analysis the Round 2 workflow can act upon.
        raw = self._llm(
            system=(
                "Analyze weather and travel data for a trip. Identify conflicts "
                "between weather safety and travel value. Return ONLY valid JSON "
                "with these fields:\n"
                '  "has_conflicts": boolean,\n'
                '  "conflicts": [string],\n'
                '  "cities_to_eliminate": [city names with NO-GO weather],\n'
                '  "best_weather_city": string,\n'
                '  "best_value_city": string,\n'
                '  "suggested_compromise": string or null,\n'
                '  "adjustments_needed": {\n'
                '    "ask_weather": {"action": "assess_weather", "cities": [], '
                '"params": {}} or null,\n'
                '    "ask_travel": {"action": "check_events_impact", '
                '"cities": [], "params": {}} or null\n'
                "  }\n"
                "Flag unsafe or severe weather, best weather versus cheapest "
                "conflicts, and event-driven price spikes."
            ),
            user=json.dumps(
                {
                    "parsed_parameters": parsed,
                    "weather": weather_results,
                    "travel": travel_result,
                },
                indent=2,
            ),
        )
        # Decode the analysis and provide defaults for optional response fields.
        analysis = _parse_json(raw)
        analysis.setdefault("conflicts", [])
        analysis.setdefault("cities_to_eliminate", [])
        analysis.setdefault("has_conflicts", bool(analysis["conflicts"]))
        analysis.setdefault("suggested_compromise", None)
        analysis.setdefault("adjustments_needed", {})
        return analysis

    def synthesize_recommendation(
        self,
        user_query: str,
        parsed: dict[str, Any],
        weather_initial: dict[str, dict[str, Any]],
        travel_initial: dict[str, Any],
        conflict_analysis: dict[str, Any],
        round_2: dict[str, Any],
    ) -> str:
        """Ask the LLM to write a final user-facing travel recommendation.

        Args:
            user_query: Original natural-language request.
            parsed: Structured trip parameters.
            weather_initial: Round 1 weather assessments by destination.
            travel_initial: Round 1 cost comparison.
            conflict_analysis: Round 2 conflict evaluation.
            round_2: Any adjusted agent results collected during negotiation.

        Returns:
            A Markdown recommendation with comparisons and travel tips.
        """
        # Include all evidence gathered so far in the final synthesis context.
        context = {
            "user_request": user_query,
            "parsed_parameters": parsed,
            "round_1_weather": weather_initial,
            "round_1_travel": travel_initial,
            "round_2_conflict_analysis": conflict_analysis,
            "round_2_adjusted_data": round_2,
        }
        # Request a consistent report structure and send the context as JSON.
        return self._llm(
            system=(
                "You are a travel advisor. Based on the multi-agent negotiation "
                "data, produce a final travel recommendation.\n\n"
                "Format:\n"
                "## Travel Recommendation: Best City for [Trip Purpose]\n"
                "### Winner: [City]\n"
                "Why the city was selected using weather, cost, and logistics.\n"
                "### Comparison Table\n"
                "| City | Weather | Temp | Alerts | Flight | Hotel/Night | "
                "Total Cost | Travel Time | Events |\n"
                "### City-by-City Breakdown\n"
                "For each city: weather summary, cost summary, pros/cons.\n"
                "### Eliminated Cities\n"
                "Cities removed and why, if any.\n"
                "### Negotiation Summary\n"
                "How the agents disagreed and what changed between rounds.\n"
                "### Packing & Travel Tips\n"
                "Weather packing, best outdoor times, and event warnings."
            ),
            user=json.dumps(context, indent=2),
        )

    def _print_cost_table(self, travel_result: dict[str, Any]) -> None:
        """Print cost and travel-time estimates in a readable CLI table.

        Args:
            travel_result: Result dictionary returned by the Travel Advisor Agent.
        """
        # Print a fixed-width header followed by one line per destination.
        print("  City       Flight   Hotel/Night   Total      Time   Rank")
        print("  ---------- -------- ------------ --------- ------- ----")
        for item in travel_result.get("comparisons", []):
            if "error" in item:
                print(f"  {item['city']:<10} {item['error']}")
                continue
            print(
                f"  {item['city']:<10} "
                f"${item['flight_cost']:<7} "
                f"${item['adjusted_hotel_per_night']:<11.2f} "
                f"${item['total_estimated']:<8.2f} "
                f"{item['travel_time_hours']:<6} "
                f"{item.get('cost_rank', '-')}"
            )

    async def negotiate(self, user_input: str) -> None:
        """Run discovery, initial assessment, negotiation, and final synthesis.

        Args:
            user_input: The user's unstructured travel comparison request.
        """
        # ===== DISCOVERY =====
        # Fetch both Agent Cards so the coordinator knows which agents are
        # available and can display their advertised skills.
        print("\n╔══════════════════════════════════════════╗")
        print("║       A2A TRAVEL COMPARATOR              ║")
        print("╚══════════════════════════════════════════╝")

        print("\n[Discovery] Contacting agents...")
        weather_card = await self.a2a.discover("weather", AGENT_URLS["weather"])
        travel_card = await self.a2a.discover("travel", AGENT_URLS["travel"])
        print(f"  Weather Agent: {weather_card.name} — {len(weather_card.skills)} skill(s)")
        for skill in weather_card.skills:
            print(f"    - {skill.id}: {skill.description}")
        print(f"  Travel Advisor Agent: {travel_card.name} — {len(travel_card.skills)} skill(s)")
        for skill in travel_card.skills:
            print(f"    - {skill.id}: {skill.description}")

        # ===== QUERY PARSING =====
        # Convert the natural-language request into validated parameters before
        # creating tasks for either agent.
        print("\n[Parse] Extracting travel parameters...")
        parsed = self.parse_query(user_input)
        print("  Destinations:")
        for city in parsed["cities"]:
            print(f"    - {city['city']}, {city['state']}")
        print(
            f"  Origin: {parsed['origin']['city']}, "
            f"{parsed['origin']['state'] or 'state unspecified'}"
        )
        print(f"  Dates: {parsed.get('travel_dates') or 'unspecified'}")
        print(f"  Duration: {parsed.get('trip_duration_days') or 'unspecified'} days")

        # ===== ROUND 1: INITIAL ASSESSMENT =====
        # Create one weather task per destination and one cost comparison task
        # for the entire destination list. They are dispatched concurrently.
        print("\n┌──────────────────────────────────────────┐")
        print("│        ROUND 1: Initial Assessment       │")
        print("└──────────────────────────────────────────┘")

        weather_tasks = [
            self.a2a.send_task(
                "weather",
                {
                    "action": "assess_weather",
                    "city": city["city"],
                    "state": city["state"],
                },
            )
            for city in parsed["cities"]
        ]
        travel_task = self.a2a.send_task(
            "travel",
            {
                "action": "compare_travel_costs",
                "cities": parsed["cities"],
                "origin": parsed["origin"]["city"],
                "trip_duration_days": parsed.get("trip_duration_days"),
            },
        )

        # Gather every Round 1 response concurrently. The travel task is last
        # in the gather arguments, so its response is the final list element.
        round_1_responses = await asyncio.gather(
            *weather_tasks,
            travel_task,
        )
        weather_responses = round_1_responses[:-1]
        travel_response = round_1_responses[-1]

        # Associate each weather assessment with its city and extract structured
        # response data from the travel comparison.
        weather_initial: dict[str, dict[str, Any]] = {}
        for city, response in zip(parsed["cities"], weather_responses):
            weather_initial[city["city"]] = _extract_data(response)

        travel_initial = _extract_data(travel_response)

        # Display Round 1 weather findings and cost estimates for the user.
        print("\n  Weather:")
        for city, assessment in weather_initial.items():
            print(f"    {city}: {assessment.get('recommendation', 'UNKNOWN')}")
            for concern in assessment.get("concerns", []):
                print(f"      - {concern}")

        print("\n  Travel:")
        self._print_cost_table(travel_initial)

        # ===== ROUND 2: CONFLICT DETECTION =====
        # Ask the LLM to compare weather safety with costs/events and identify
        # conflicts or cities that should not be considered.
        print("\n┌──────────────────────────────────────────┐")
        print("│      ROUND 2: Conflict Resolution        │")
        print("└──────────────────────────────────────────┘")

        print("  Analyzing weather and travel results...")
        conflict_analysis = self.detect_conflicts(
            weather_initial,
            travel_initial,
            parsed,
        )

        if not conflict_analysis.get("has_conflicts"):
            print("  No conflicts detected — Round 1 results are acceptable.")
        else:
            print("  CONFLICTS DETECTED:")
            for conflict in conflict_analysis.get("conflicts", []):
                print(f"    - {conflict}")

        # Keep follow-up results and task indexes together. Tasks can include
        # recalculating after elimination, checking events, or rechecking weather.
        round_2: dict[str, Any] = {}
        adjusted_tasks: list[asyncio.Task[TaskSendResponse]] = []

        # If NO-GO destinations were identified, request a new travel
        # comparison using only destinations that remain under consideration.
        eliminated = [
            city
            for city in conflict_analysis.get("cities_to_eliminate", [])
            if isinstance(city, str)
        ]
        if eliminated:
            eliminated_set = {city.lower() for city in eliminated}
            remaining_cities = [
                city
                for city in parsed["cities"]
                if city["city"].lower() not in eliminated_set
            ]
            if remaining_cities:
                round_2["eliminated_cities"] = eliminated
                adjusted_tasks.append(
                    asyncio.create_task(
                        self.a2a.send_task(
                            "travel",
                            {
                                "action": "compare_travel_costs",
                                "cities": remaining_cities,
                                "origin": parsed["origin"]["city"],
                                "trip_duration_days": parsed.get("trip_duration_days"),
                            },
                        )
                    )
                )
                round_2["eliminated_travel_task"] = len(adjusted_tasks) - 1

        # If the best-weather and best-value cities differ, ask the Travel Agent
        # to check event impact in the former and the Weather Agent to recheck
        # the latter for a morning time preference.
        best_weather = conflict_analysis.get("best_weather_city")
        best_value = conflict_analysis.get("best_value_city")
        if conflict_analysis.get("has_conflicts") and best_weather and best_value:
            if str(best_weather).lower() != str(best_value).lower():
                round_2["event_impact_city"] = best_weather
                round_2["mitigation_weather_city"] = best_value
                adjusted_tasks.append(
                    asyncio.create_task(
                        self.a2a.send_task(
                            "travel",
                            {
                                "action": "check_events_impact",
                                "city": best_weather,
                                "travel_dates": parsed.get("travel_dates", ""),
                            },
                        )
                    )
                )
                round_2["event_impact_task"] = len(adjusted_tasks) - 1
                adjusted_tasks.append(
                    asyncio.create_task(
                        self.a2a.send_task(
                            "weather",
                            {
                                "action": "assess_weather",
                                "city": best_value,
                                "state": next(
                                    (
                                        city["state"]
                                        for city in parsed["cities"]
                                        if city["city"].lower() == str(best_value).lower()
                                    ),
                                    "",
                                ),
                                "time_preference": "morning",
                            },
                        )
                    )
                )
                round_2["mitigation_weather_task"] = len(adjusted_tasks) - 1

        # Run requested follow-ups together, then map their responses to
        # descriptive dictionary keys for display and final synthesis.
        if adjusted_tasks:
            results = await asyncio.gather(*adjusted_tasks)
            for key in (
                "eliminated_travel_task",
                "event_impact_task",
                "mitigation_weather_task",
            ):
                if key not in round_2:
                    continue
                index = round_2[key]
                round_2[key.removesuffix("_task")] = _extract_data(results[index])

            # Print the key Round 2 results that can influence the recommendation.
            if "eliminated_cities" in round_2:
                print(
                    "  Eliminated: "
                    + ", ".join(str(city) for city in round_2["eliminated_cities"])
                )
                if "eliminated_travel" in round_2:
                    self._print_cost_table(round_2["eliminated_travel"])
            if "event_impact" in round_2:
                print(
                    f"  Event impact for {round_2['event_impact'].get('city')}: "
                    f"{round_2['event_impact'].get('pricing_impact', 'unknown')}"
                )
            if "mitigation_weather" in round_2:
                assessment = round_2["mitigation_weather"]
                print(
                    f"  Morning weather for {best_value}: "
                    f"{assessment.get('recommendation', 'UNKNOWN')}"
                )
        elif conflict_analysis.get("has_conflicts"):
            print("  Conflict noted; no additional agent adjustment was required.")

        # ===== ROUND 3: FINAL SYNTHESIS =====
        # Combine the original query, Round 1 data, conflict analysis, and any
        # Round 2 results into the final travel recommendation.
        print("\n┌──────────────────────────────────────────┐")
        print("│        ROUND 3: Final Synthesis          │")
        print("└──────────────────────────────────────────┘")
        print("  Generating final travel recommendation...")

        recommendation = self.synthesize_recommendation(
            user_query=user_input,
            parsed=parsed,
            weather_initial=weather_initial,
            travel_initial=travel_initial,
            conflict_analysis=conflict_analysis,
            round_2=round_2,
        )
        print("\n" + "=" * 72)
        print(recommendation)
        print("=" * 72)

    async def cleanup(self) -> None:
        """Close the coordinator's HTTP client after the CLI finishes."""
        await self.a2a.close()


async def main() -> None:
    """Run the interactive coordinator CLI and always close its HTTP client."""
    # Create one coordinator for this CLI session and explain the expected
    # agent endpoints before prompting for queries.
    coordinator = TravelCoordinator()
    print("╔══════════════════════════════════════════╗")
    print("║     A2A Travel Comparator — Coordinator  ║")
    print("╠══════════════════════════════════════════╣")
    print("║  Weather Agent  → localhost:5001         ║")
    print("║  Travel Agent   → localhost:5003         ║")
    print("╚══════════════════════════════════════════╝")
    print("\nType a travel comparison query, or 'quit' to exit.")
    print("Example: Compare Austin, Miami, and Denver from NYC next week")

    try:
        # Allow multiple queries to be handled without restarting the process.
        while True:
            try:
                query = input("\nQuery: ").strip()
                if not query:
                    continue
                if query.lower() == "quit":
                    break
                await coordinator.negotiate(query)
            # Handle interruptions at the prompt and report request failures
            # without silently terminating the interactive loop.
            except KeyboardInterrupt:
                print("\nInterrupted.")
                break
            except Exception as error:
                print(f"\nError: {error}")
                print(
                    "Make sure the Weather Agent is running on :5001 "
                    "and the Travel Agent is running on :5003."
                )
    finally:
        # Release HTTP resources on normal exit, interruption, or failure.
        await coordinator.cleanup()


# Start the asynchronous command-line application when run directly.
if __name__ == "__main__":
    asyncio.run(main())
