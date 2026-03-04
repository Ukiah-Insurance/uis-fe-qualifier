import logging
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from agents.shared.user_data import UserData

logger = logging.getLogger("mutual-qualifier")

RunContext_T = RunContext[UserData]

@function_tool()
async def proceed_to_intent(context: RunContext_T):
    """Move to intent qualification"""
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("intentqualifier")