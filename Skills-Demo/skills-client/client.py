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

# MCP client APIs for opening a session and launching a server over stdio.
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# OpenRouter exposes an OpenAI-compatible API used for natural-language requests.
from openai import OpenAI
from dotenv import load_dotenv

# Load optional local configuration, including OPENROUTER_API_KEY from .env.
load_dotenv()


class MCPSkillsClient:
    """Connect to an MCP server and expose its tools, resources, and prompts."""

    def __init__(self):
        """Initialize MCP connection state, caches, and the LLM client."""
        # The session is set after connecting; the exit stack owns its lifetimes.
        self.session: Optional[ClientSession] = None
        self.exit_stack = AsyncExitStack()
        # OpenRouter is OpenAI API-compatible, so configure its endpoint here.
        self.openai = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=os.getenv("OPENROUTER_API_KEY"),
        )
        # Cache server capabilities after connecting so commands can list them.
        self.tools_cache = []
        self.prompts_cache = []
        self.resources_cache = []

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------

    async def connect_to_server(self, server_script_path: str):
        """Launch an MCP server over stdio, initialize a session, and list capabilities.

        Args:
            server_script_path: Path to a Python or JavaScript MCP server script.

        Raises:
            ValueError: If the server script is not a .py or .js file.
        """
        # Select a runtime based on the script extension and reject unsupported types.
        is_python = server_script_path.endswith(".py")
        is_js = server_script_path.endswith(".js")
        if not (is_python or is_js):
            raise ValueError("Server script must be a .py or .js file")

        command = "python" if is_python else "node"
        # stdio transport starts the server as a child process and connects its pipes.
        server_params = StdioServerParameters(
            command=command,
            args=[server_script_path],
            env=None,
        )

        # Keep both the transport and MCP session open for the client's lifetime.
        stdio_transport = await self.exit_stack.enter_async_context(
            stdio_client(server_params)
        )
        self.stdio, self.write = stdio_transport
        self.session = await self.exit_stack.enter_async_context(
            ClientSession(self.stdio, self.write)
        )

        # Complete MCP initialization before requesting the server's capabilities.
        await self.session.initialize()

        # Discover and cache the three MCP primitives exposed by the server.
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
        """Convert cached MCP tool definitions into OpenAI function schemas.

        Returns:
            Tool definitions that can be supplied to an OpenAI-compatible chat API.
        """
        # Preserve the MCP tool's name, description, and input schema for the LLM.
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
        """Ask the LLM to respond, executing MCP tools it requests until it is done.

        Args:
            messages: Conversation history in OpenAI chat-message format.

        Returns:
            Text produced by the LLM across its response turns.
        """
        # Advertise currently available MCP tools so the model can request them.
        available_tools = self._mcp_tools_to_openai_format()
        final_text = []

        # Start with the user's prompt (and any supplied context/messages).
        response = self.openai.chat.completions.create(
            model="openai/gpt-6-luna",
            max_tokens=2000,
            messages=messages,
            tools=available_tools if available_tools else None,
        )

        message = response.choices[0].message
        if message.content:
            final_text.append(message.content)

        # Continue while the model asks to call tools; send each result back
        # under its tool-call ID so the model can use it in the next turn.
        while message.tool_calls:
            messages.append(message)

            for tool_call in message.tool_calls:
                tool_name = tool_call.function.name
                tool_args = json.loads(tool_call.function.arguments)

                # Execute the requested function on the connected MCP server.
                print(f"  -> Calling tool: {tool_name}({tool_args})")
                result = await self.session.call_tool(tool_name, tool_args)

                # Flatten text content from the MCP result for the chat API.
                tool_result_text = ""
                for content_item in result.content:
                    if hasattr(content_item, "text"):
                        tool_result_text += content_item.text

                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": tool_result_text,
                })

            # Ask the model to continue with the newly appended tool results.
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
        """Print each cached resource URI and its description."""
        print("\nAvailable Resources:")
        if not self.resources_cache:
            print("  (none)")
            return
        # Show a fallback description where the server did not provide one.
        for r in self.resources_cache:
            desc = r.description or "(no description)"
            print(f"  - {r.uri}")
            print(f"    {desc}")

    async def read_resource(self, uri: str):
        """Ask the MCP server to read a resource and print its text contents.

        Args:
            uri: The resource URI to read, such as ``weather://state-codes``.
        """
        try:
            # Resources are read by URI and returned as one or more content blocks.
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
        """Print cached MCP prompts, descriptions, and declared arguments."""
        print("\nAvailable Skills (Prompts):")
        if not self.prompts_cache:
            print("  (none)")
            return
        # MCP prompts are presented to users as reusable skills.
        for p in self.prompts_cache:
            args = [a.name for a in p.arguments] if p.arguments else []
            desc = p.description or "(no description)"
            print(f"  - {p.name}")
            print(f"    {desc}")
            if args:
                print(f"    Arguments: {', '.join(args)}")

    async def invoke_skill(self, skill_name: str):
        """Get a named prompt, collect its arguments, and run it with tool access.

        Args:
            skill_name: Name of the MCP prompt to invoke.
        """
        # Resolve the selected skill to the prompt definition advertised by MCP.
        prompt_def = None
        for p in self.prompts_cache:
            if p.name == skill_name:
                prompt_def = p
                break

        if not prompt_def:
            print(f"\nSkill '{skill_name}' not found. Use /skills to see available skills.")
            return

        # Prompt interactively for any arguments declared by the server.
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

        # Ask the MCP server to render the selected prompt with user arguments.
        prompt_result = await self.session.get_prompt(skill_name, arguments)

        # Convert MCP prompt messages into the chat API's role/content structure.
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

        # If the prompt names known resources, fetch them and add their text as context.
        resource_context = await self._gather_resource_context(messages)
        if resource_context:
            messages.insert(0, {
                "role": "system",
                "content": f"The following reference data is available from the server:\n\n{resource_context}",
            })

        # Let the model follow the prompt instructions and call MCP tools as needed.
        result = await self._run_openai_with_tools(messages)
        print(f"\n{result}")

    async def _gather_resource_context(self, messages: list[dict]) -> str:
        """Fetch cached resources whose URIs are explicitly mentioned in messages.

        Args:
            messages: Prompt messages that may contain resource URI references.

        Returns:
            The text of matched resources, joined into a context string.
        """
        # Search all message text for URIs advertised by the connected server.
        resource_texts = []
        all_text = " ".join(m.get("content", "") for m in messages)

        for r in self.resources_cache:
            uri_str = str(r.uri)
            if uri_str in all_text:
                try:
                    # Attach matching resource content to the prompt context.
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
        """Answer a plain-language query using the LLM and discovered tools.

        Args:
            query: User question or request.

        Returns:
            The model's final text response.
        """
        # Free-form requests start a new conversation with no skill template.
        messages = [{"role": "user", "content": query}]
        return await self._run_openai_with_tools(messages)

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    async def chat_loop(self):
        """Read user input and dispatch commands, skills, or free-form queries."""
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
                # Read a command/query; empty input is ignored and quit exits.
                query = input("Query: ").strip()
                if not query:
                    continue

                if query.lower() == "quit":
                    break

                # --- Built-in command dispatch ---
                # Each recognized slash command performs a local client action
                # or invokes the corresponding MCP resource/prompt operation.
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
                # Non-command text goes to the LLM, which may call MCP tools.
                response = await self.process_query(query)
                print(f"\n{response}")

            # Keep the interactive session usable after interruption or request errors.
            except KeyboardInterrupt:
                print("\nInterrupted.")
                break
            except Exception as e:
                print(f"\nError: {e}")

    async def cleanup(self):
        """Close the MCP session and stdio process managed by the exit stack."""
        await self.exit_stack.aclose()


async def main():
    """Validate CLI arguments, connect to the server, run chat, and clean up."""
    # Require the MCP server script path as the first command-line argument.
    if len(sys.argv) < 2:
        print("Usage: python client.py <path_to_server_script>")
        sys.exit(1)

    client = MCPSkillsClient()
    try:
        # Connect first so the chat loop can use the server's discovered features.
        await client.connect_to_server(sys.argv[1])
        await client.chat_loop()
    finally:
        # Ensure subprocess and session resources are released on exit or error.
        await client.cleanup()


# Run the async entry point when this script is launched directly.
if __name__ == "__main__":
    asyncio.run(main())
