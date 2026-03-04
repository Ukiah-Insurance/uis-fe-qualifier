import logging
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from agents.shared.user_data import UserData
from livekit.agents import get_job_context
from livekit import api
from agents.registry import AgentRegistry

logger = logging.getLogger("mutual-qualifier")
RunContext_T = RunContext[UserData]


@function_tool()
async def on_tcpa_consent_given(context: RunContext_T):
    """User gave consent — proceed with the call flow."""
    userdata = context.userdata
    userdata.customer_tcpa_consent = True
    logger.info("TCPA consent given - proceeding to DOBCollector")

    return AgentRegistry.get_agent("dobcollector")



@function_tool()
async def on_tcpa_consent_not_given(context: RunContext_T) -> None:
    """Use this tool to indicate that TCPA consent has not been given and you should move to dobCollector."""
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("dobcollector")