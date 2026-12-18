"""
Minimal A2A (Agent-to-Agent) protocol types and helpers.

Implements the core subset of the A2A spec:
  - Agent Cards   (discovery)
  - Tasks         (unit of work)
  - Messages      (communication within tasks)
  - Parts         (text + structured data within messages)
"""

from __future__ import annotations

import uuid
from enum import Enum
from typing import Any

# Pydantic validates values against declared types and provides JSON-friendly
# serialization for the protocol objects sent over HTTP.
# BaseModel is the base class for those validated models; Field customizes
# individual fields, including generated defaults such as unique task IDs.
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Agent Card — discovery metadata describing an agent's identity and abilities
# ---------------------------------------------------------------------------

class AgentSkill(BaseModel):
    """Describe one task or capability an agent advertises to other agents."""

    # Stable machine-readable identifier and user-facing skill information.
    id: str
    name: str
    description: str
    # Optional labels and example requests help clients understand when to use it.
    tags: list[str] = []
    examples: list[str] = []


class AgentCapabilities(BaseModel):
    """Declare optional protocol features supported by an agent."""

    # False means the agent responds with a complete task response, not a stream.
    streaming: bool = False
    # Indicates whether the agent can send task updates without a client request.
    push_notifications: bool = False


class AgentCard(BaseModel):
    """Represent an agent's public discovery document.

    Coordinators retrieve this information to identify an agent, contact its
    endpoint, and learn which skills it offers.
    """

    # Identity and endpoint information required to discover and address the agent.
    name: str
    description: str
    url: str
    # Version and capabilities have defaults for simple non-streaming agents.
    version: str = "1.0"
    capabilities: AgentCapabilities = AgentCapabilities()
    # Advertised operations that clients can use to select a suitable agent.
    skills: list[AgentSkill] = []


# ---------------------------------------------------------------------------
# Message Parts — typed content blocks carried inside a message
# ---------------------------------------------------------------------------

class TextPart(BaseModel):
    """Carry human-readable text as one part of an A2A message."""

    # The discriminator identifies this part as text.
    type: str = "text"
    text: str


class DataPart(BaseModel):
    """Carry structured key/value data as one part of an A2A message."""

    # The discriminator identifies this part as structured data.
    type: str = "data"
    data: dict[str, Any]


# A message part is either human-readable text or structured application data.
Part = TextPart | DataPart


# ---------------------------------------------------------------------------
# Message — one user or agent contribution to a task
# ---------------------------------------------------------------------------

class Message(BaseModel):
    """Group typed content parts under the role of the message author."""

    # Identifies who sent the message; this demo uses "user" and "agent".
    role: str  # "user" or "agent"
    # Messages may combine text and structured data in separate parts.
    parts: list[Part]


# ---------------------------------------------------------------------------
# Task — a unit of work with a lifecycle and message history
# ---------------------------------------------------------------------------

class TaskState(str, Enum):
    """Possible lifecycle states for a task handled by an agent."""

    # A task has been received but has not started processing.
    SUBMITTED = "submitted"
    # The agent is currently processing the task.
    WORKING = "working"
    # The agent finished the task successfully.
    COMPLETED = "completed"
    # The agent could not complete the task.
    FAILED = "failed"


class TaskStatus(BaseModel):
    """Wrap the current lifecycle state of a task."""

    state: TaskState


class Task(BaseModel):
    """Represent a task and the messages exchanged while completing it."""

    # Generate a distinct identifier for each task unless one is supplied.
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    # New tasks begin in the submitted state.
    status: TaskStatus = TaskStatus(state=TaskState.SUBMITTED)
    # Keep the conversation associated with this unit of work.
    messages: list[Message] = []


# ---------------------------------------------------------------------------
# Request / response models for the A2A HTTP task endpoint
# ---------------------------------------------------------------------------

class TaskSendRequest(BaseModel):
    """Model the body of POST /a2a/tasks/send.

    The request identifier correlates the submitted message with its response.
    """

    # Create a unique correlation ID for this request by default.
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    message: Message


class TaskSendResponse(BaseModel):
    """Model the result returned by POST /a2a/tasks/send."""

    # Echo the request ID so callers can match responses to requests.
    id: str
    # Report whether the agent completed or failed the submitted task.
    status: TaskStatus
    # Include the agent's response messages, if any.
    messages: list[Message] = []


# ---------------------------------------------------------------------------
# Helpers — construct messages and extract their content
# ---------------------------------------------------------------------------

def make_user_message(text: str = "", data: dict | None = None) -> Message:
    """Build a user-role message from optional text and structured data.

    Args:
        text: Human-readable content to include, if non-empty.
        data: Structured payload to include, if provided and non-empty.

    Returns:
        A Message whose parts contain the supplied content in text-then-data order.
    """
    # Only add parts for content that was provided; an empty request has no parts.
    parts: list[Part] = []
    if text:
        parts.append(TextPart(text=text))
    if data:
        parts.append(DataPart(data=data))
    return Message(role="user", parts=parts)


def make_agent_message(text: str = "", data: dict | None = None) -> Message:
    """Build an agent-role response from optional text and structured data.

    Args:
        text: Human-readable response content, if non-empty.
        data: Structured result payload, if provided and non-empty.

    Returns:
        An agent Message containing the provided text and/or data parts.
    """
    # Keep the same text-then-data part ordering used for user messages.
    parts: list[Part] = []
    if text:
        parts.append(TextPart(text=text))
    if data:
        parts.append(DataPart(data=data))
    return Message(role="agent", parts=parts)


def extract_text(message: Message) -> str:
    """Join all text parts from a message into one string.

    Non-text parts are ignored; text parts retain their original order and are
    separated by newline characters.
    """
    # Filter by concrete part type before reading its text field.
    return "\n".join(p.text for p in message.parts if isinstance(p, TextPart))


def extract_data(message: Message) -> dict:
    """Merge all structured data parts from a message into one dictionary.

    If multiple data parts contain the same key, the later part's value
    overwrites the earlier value.
    """
    # Accumulate data parts in message order to provide one convenient payload.
    merged: dict[str, Any] = {}
    for p in message.parts:
        if isinstance(p, DataPart):
            merged.update(p.data)
    return merged
