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

load_dotenv()

AGENT_URLS = {
    "weather": "http://localhost:5001",
    "travel": "http://localhost:5003",
}


class A2AClient:
    def __init__(self) -> None:
        self.http = httpx.AsyncClient(timeout=60.0)
        self.agents: dict[str, AgentCard] = {}

    async def discover(self, name: str, base_url: str) -> AgentCard:
        response = await self.http.get(f"{base_url}/.well-known/agent.json")
        response.raise_for_status()
        card = AgentCard(**response.json())
        self.agents[name] = card
        return card

    async def send_task(
        self,
        name: str,
        data: dict[str, Any],
        text: str = "",
    ) -> TaskSendResponse:
        message = make_user_message(text=text, data=data)
        request = TaskSendRequest(message=message)
        response = await self.http.post(
            f"{AGENT_URLS[name]}/a2a/tasks/send",
            json=request.model_dump(),
        )
        response.raise_for_status()
        return TaskSendResponse(**response.json())

    async def close(self) -> None:
        await self.http.aclose()


def _extract_data(response: TaskSendResponse) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for message in response.messages:
        for part in message.parts:
            if isinstance(part, DataPart):
                result.update(part.data)
    return result


def _parse_json(raw: str) -> dict[str, Any]:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1]
    if raw.endswith("```"):
        raw = raw.rsplit("```", 1)[0]
    return json.loads(raw.strip())


class TravelCoordinator:
    def __init__(self) -> None:
        self.a2a = A2AClient()
        self.openai = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=os.getenv("OPENROUTER_API_KEY"),
        )

    def _llm(self, system: str, user: str) -> str:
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
        parsed = _parse_json(raw)
        cities = parsed.get("cities")
        origin = parsed.get("origin")
        if not isinstance(cities, list) or len(cities) < 2:
            raise ValueError("The query must identify at least two destination cities.")
        if not isinstance(origin, dict) or not origin.get("city"):
            raise ValueError("The query must identify an origin city.")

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
        context = {
            "user_request": user_query,
            "parsed_parameters": parsed,
            "round_1_weather": weather_initial,
            "round_1_travel": travel_initial,
            "round_2_conflict_analysis": conflict_analysis,
            "round_2_adjusted_data": round_2,
        }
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

        round_1_responses = await asyncio.gather(
            *weather_tasks,
            travel_task,
        )
        weather_responses = round_1_responses[:-1]
        travel_response = round_1_responses[-1]

        weather_initial: dict[str, dict[str, Any]] = {}
        for city, response in zip(parsed["cities"], weather_responses):
            weather_initial[city["city"]] = _extract_data(response)

        travel_initial = _extract_data(travel_response)

        print("\n  Weather:")
        for city, assessment in weather_initial.items():
            print(f"    {city}: {assessment.get('recommendation', 'UNKNOWN')}")
            for concern in assessment.get("concerns", []):
                print(f"      - {concern}")

        print("\n  Travel:")
        self._print_cost_table(travel_initial)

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

        round_2: dict[str, Any] = {}
        adjusted_tasks: list[asyncio.Task[TaskSendResponse]] = []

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
        await self.a2a.close()


async def main() -> None:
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
        while True:
            try:
                query = input("\nQuery: ").strip()
                if not query:
                    continue
                if query.lower() == "quit":
                    break
                await coordinator.negotiate(query)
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
        await coordinator.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
