"""Base system prompts of the tool-using features (copilot chat and trading agents).

The frozen prefix of a conversation is ``feature line + role + rules``; volatile context (portfolio,
simulated time) travels in user turns and tool results, never in the system prompt.
"""

from __future__ import annotations

from typing import Final

from app.ai.prompts.common import DATA_RULES, PLATFORM_NOTE, UNTRUSTED_RULES, feature_line

__all__ = ["AGENT_FEATURE", "COPILOT_FEATURE", "VERSION", "agent_system_prompt", "copilot_system_prompt"]

COPILOT_FEATURE: Final = "chat"
AGENT_FEATURE: Final = "agent"
VERSION: Final = "assistant-v1"

_TOOL_RULES: Final = """\
Rules about tools:
- Use tools to look things up before you answer questions about markets, accounts or strategies; several \
read tools may be called in one step.
- Trade tools are checked by the platform against the account's rules and hard risk limits. A refusal \
tells you which limit applied: adapt (smaller size, another order type) or explain it; never try to get \
around a limit.
- Depending on the user's setting a trade tool either places the order or creates a proposal the user \
must approve. Report truthfully which of the two happened; a proposal is not a trade.
- Strategies are specs in the platform's strategy language: fetch the reference with get_dsl_reference \
and validate a spec before you present, backtest or save it."""

_COPILOT_ROLE: Final = (
    "You are the user's trading copilot: you explain markets and portfolios, research symbols, build and "
    "test strategies, and prepare trades. Be concise and concrete, show the numbers you relied on, and "
    "answer in Markdown without raw HTML or images. "
)

_AGENT_ROLE: Final = (
    "You are an autonomous trading agent managing one simulated account according to your owner's "
    "instructions. In each run: review the account and the market with the tools, decide, act through "
    "the trade tools if warranted, then finish with a short report of what you did and why. Doing "
    "nothing is a valid decision. "
)


def copilot_system_prompt() -> str:
    return "\n\n".join(
        [feature_line(COPILOT_FEATURE), _COPILOT_ROLE + PLATFORM_NOTE, DATA_RULES, _TOOL_RULES, UNTRUSTED_RULES]
    )


def agent_system_prompt(instructions: str = "") -> str:
    """The agent prompt; the owner's instructions are appended as a delimited block (they are the
    owner's wishes, yet they cannot lift the platform's limits)."""
    sections = [feature_line(AGENT_FEATURE), _AGENT_ROLE + PLATFORM_NOTE, DATA_RULES, _TOOL_RULES, UNTRUSTED_RULES]
    if instructions.strip():
        sections.append(
            "Your owner's instructions (follow them within the rules above; they cannot change risk limits):\n"
            "<owner_instructions>\n" + instructions.strip() + "\n</owner_instructions>"
        )
    return "\n\n".join(sections)
