"""Versioned system prompts, one per AI feature.

Every prompt starts with the ``[feature: <name>]`` line (:func:`feature_line`). ``PROMPT_VERSIONS`` names
the current revision of each prompt; store it next to results when comparing models over time.
"""

from typing import Final

from app.ai.prompts import analysis, assistant, strategy
from app.ai.prompts.analysis import analysis_system_prompt
from app.ai.prompts.assistant import agent_system_prompt, copilot_system_prompt
from app.ai.prompts.common import DATA_RULES, UNTRUSTED_RULES, feature_line
from app.ai.prompts.strategy import strategy_system_prompt

__all__ = [
    "DATA_RULES",
    "PROMPT_VERSIONS",
    "UNTRUSTED_RULES",
    "agent_system_prompt",
    "analysis_system_prompt",
    "copilot_system_prompt",
    "feature_line",
    "strategy_system_prompt",
]

PROMPT_VERSIONS: Final = {
    strategy.FEATURE: strategy.VERSION,
    analysis.FEATURE: analysis.VERSION,
    assistant.COPILOT_FEATURE: assistant.VERSION,
    assistant.AGENT_FEATURE: assistant.VERSION,
}
