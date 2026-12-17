"""
MCP Skills Client — demonstrates discovery and use of all three MCP primitives:
  1. Tools      — callable functions
  2. Resources  — server-exposed data
  3. Prompts    — reusable skill templates

Commands:
  /tools               List available tools
  /resources           List available resources
  /resource <uri>      Read a specific resource
  /skills              List available prompts (skills)
  /skill <name>        Invoke a skill (will prompt for arguments)
  quit                 Exit the client

Any other input is treated as a free-form query using tools only.
"""

import asyncio
import json
import os
import sys
from typing import Optional
from contextlib import AsyncExitStack

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()


class MCPSkillsClient:
    def __init__(self):
        self.session: Optional[ClientSession] = None
        self.exit_stack = AsyncExitStack()
        # OpenRouter speaks the OpenAI API, so the OpenAI SDK works with a different base_url
        self.openai = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=os.getenv("OPENROUTER_API_KEY"),
        )
        self.tools_cache = []
        self.prompts_cache = []
        self.resources_cache = []

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------

    async def connect_to_server(self, server_script_path: str):
        """Connect to an MCP server and discover all primitives."""
        is_python = server_script_path.endswith(".py")
        is_js = server_script_path.endswith(".js")
        if not (is_python or is_js):
            raise ValueError("Server script must be a .py or .js file")

        command = "python" if is_python else "node"
        server_params = StdioServerParameters(
            command=command,
            args=[server_script_path],
            env=None,
        )

        stdio_transport = await self.exit_stack.enter_async_context(
            stdio_client(server_params)
        )
        self.stdio, self.write = stdio_transport
        self.session = await self.exit_stack.enter_async_context(
            ClientSession(self.stdio, self.write)
        )

        await self.session.initialize()

        # Discover all three primitives
        tools_resp = await self.session.list_tools()
        self.tools_cache = tools_resp.tools

        prompts_resp = await self.session.list_prompts()
        self.prompts_cache = prompts_resp.prompts

        resources_resp = await self.session.list_resources()
        self.resources_cache = resources_resp.resources

        print("\n--- Connected to MCP Server ---")
        print(f"  Tools:     {[t.name for t in self.tools_cache]}")
        print(f"  Resources: {[r.uri for r in self.resources_cache]}")
        print(f"  Skills:    {[p.name for p in self.prompts_cache]}")
        print("-------------------------------")

    # ------------------------------------------------------------------
    # OpenAI tool-calling helpers
    # ------------------------------------------------------------------

    def _mcp_tools_to_openai_format(self) -> list[dict]:
        """Convert MCP tools to OpenAI function-calling format."""
        openai_tools = []
        for tool in self.tools_cache:
            openai_tools.append({
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.inputSchema,
                },
            })
        return openai_tools

    async def _run_openai_with_tools(self, messages: list[dict]) -> str:
        """Send messages to OpenAI, handle tool calls in a loop, return final text."""
        available_tools = self._mcp_tools_to_openai_format()
        final_text = []

        response = self.openai.chat.completions.create(
            model="openai/gpt-6-luna",
            max_tokens=2000,
            messages=messages,
            tools=available_tools if available_tools else None,
        )

        message = response.choices[0].message
        if message.content:
            final_text.append(message.content)

        while message.tool_calls:
            messages.append(message)

            for tool_call in message.tool_calls:
                tool_name = tool_call.function.name
                tool_args = json.loads(tool_call.function.arguments)

                print(f"  -> Calling tool: {tool_name}({tool_args})")
                result = await self.session.call_tool(tool_name, tool_args)

                tool_result_text = ""
                for content_item in result.content:
                    if hasattr(content_item, "text"):
                        tool_result_text += content_item.text

                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": tool_result_text,
                })

            response = self.openai.chat.completions.create(
                model="openai/gpt-6-luna",
                max_tokens=2000,
                messages=messages,
                tools=available_tools,
            )

            message = response.choices[0].message
            if message.content:
                final_text.append(message.content)

        return "\n".join(final_text)

    # ------------------------------------------------------------------
    # Primitives: Resources
    # ------------------------------------------------------------------

    async def list_resources(self):
        """Print all available resources."""
        print("\nAvailable Resources:")
        if not self.resources_cache:
            print("  (none)")
            return
        for r in self.resources_cache:
            desc = r.description or "(no description)"
            print(f"  - {r.uri}")
            print(f"    {desc}")

    async def read_resource(self, uri: str):
        """Read and display a resource by URI."""
        try:
            result = await self.session.read_resource(uri)
            print(f"\nResource [{uri}]:")
            for content_item in result.contents:
                if hasattr(content_item, "text"):
                    print(content_item.text)
        except Exception as e:
            print(f"\nError reading resource: {e}")

    # ------------------------------------------------------------------
    # Primitives: Prompts (Skills)
    # ------------------------------------------------------------------

    async def list_skills(self):
        """Print all available skills with their arguments."""
        print("\nAvailable Skills (Prompts):")
        if not self.prompts_cache:
            print("  (none)")
            return
        for p in self.prompts_cache:
            args = [a.name for a in p.arguments] if p.arguments else []
            desc = p.description or "(no description)"
            print(f"  - {p.name}")
            print(f"    {desc}")
            if args:
                print(f"    Arguments: {', '.join(args)}")

    async def invoke_skill(self, skill_name: str):
        """Invoke a skill by name — prompts user for arguments, then runs it."""
        # Find the prompt definition
        prompt_def = None
        for p in self.prompts_cache:
            if p.name == skill_name:
                prompt_def = p
                break

        if not prompt_def:
            print(f"\nSkill '{skill_name}' not found. Use /skills to see available skills.")
            return

        # Collect arguments from the user
        arguments = {}
        if prompt_def.arguments:
            print(f"\nSkill '{skill_name}' requires the following arguments:")
            for arg in prompt_def.arguments:
                required_tag = " (required)" if arg.required else " (optional)"
                desc = arg.description or ""
                value = input(f"  {arg.name}{required_tag} {desc}: ").strip()
                if value:
                    arguments[arg.name] = value

        print(f"\nInvoking skill '{skill_name}'...")

        # Get the prompt messages from the server
        prompt_result = await self.session.get_prompt(skill_name, arguments)

        # Convert MCP prompt messages to OpenAI message format
        messages = []
        for msg in prompt_result.messages:
            content_text = ""
            if hasattr(msg.content, "text"):
                content_text = msg.content.text
            elif isinstance(msg.content, str):
                content_text = msg.content

            messages.append({
                "role": msg.role,
                "content": content_text,
            })

        # Also read any resources referenced in the prompt and inject as context
        resource_context = await self._gather_resource_context(messages)
        if resource_context:
            messages.insert(0, {
                "role": "system",
                "content": f"The following reference data is available from the server:\n\n{resource_context}",
            })

        # Run through OpenAI with tool calling
        result = await self._run_openai_with_tools(messages)
        print(f"\n{result}")

    async def _gather_resource_context(self, messages: list[dict]) -> str:
        """Check prompt text for resource URI references and pre-fetch them."""
        resource_texts = []
        all_text = " ".join(m.get("content", "") for m in messages)

        for r in self.resources_cache:
            uri_str = str(r.uri)
            if uri_str in all_text:
                try:
                    result = await self.session.read_resource(r.uri)
                    for content_item in result.contents:
                        if hasattr(content_item, "text"):
                            resource_texts.append(
                                f"[Resource: {uri_str}]\n{content_item.text}"
                            )
                except Exception:
                    pass

        return "\n\n".join(resource_texts)

    # ------------------------------------------------------------------
    # Free-form query (tools only, no skill template)
    # ------------------------------------------------------------------

    async def process_query(self, query: str) -> str:
        """Process a free-form query using OpenAI with tool calling."""
        messages = [{"role": "user", "content": query}]
        return await self._run_openai_with_tools(messages)

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    async def chat_loop(self):
        """Interactive chat loop with command support."""
        print("\nMCP Skills Client Started!")
        print("Commands:")
        print("  /tools               List available tools")
        print("  /resources           List available resources")
        print("  /resource <uri>      Read a specific resource")
        print("  /skills              List available skills (prompts)")
        print("  /skill <name>        Invoke a skill interactively")
        print("  quit                 Exit")
        print()

        while True:
            try:
                query = input("Query: ").strip()
                if not query:
                    continue

                if query.lower() == "quit":
                    break

                # --- Command dispatch ---
                if query == "/tools":
                    print("\nAvailable Tools:")
                    for t in self.tools_cache:
                        print(f"  - {t.name}: {t.description}")
                    continue

                if query == "/resources":
                    await self.list_resources()
                    continue

                if query.startswith("/resource "):
                    uri = query[len("/resource "):].strip()
                    await self.read_resource(uri)
                    continue

                if query == "/skills":
                    await self.list_skills()
                    continue

                if query.startswith("/skill "):
                    skill_name = query[len("/skill "):].strip()
                    await self.invoke_skill(skill_name)
                    continue

                if query.startswith("/"):
                    print("Unknown command. Type /skills, /tools, /resources, or just ask a question.")
                    continue

                # --- Free-form query ---
                response = await self.process_query(query)
                print(f"\n{response}")

            except KeyboardInterrupt:
                print("\nInterrupted.")
                break
            except Exception as e:
                print(f"\nError: {e}")

    async def cleanup(self):
        await self.exit_stack.aclose()


async def main():
    if len(sys.argv) < 2:
        print("Usage: python client.py <path_to_server_script>")
        sys.exit(1)

    client = MCPSkillsClient()
    try:
        await client.connect_to_server(sys.argv[1])
        await client.chat_loop()
    finally:
        await client.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
