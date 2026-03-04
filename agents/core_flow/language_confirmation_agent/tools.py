import logging
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from livekit import api
from agents.shared.user_data import UserData
from livekit.agents import get_job_context
from .prompts import ENGLISH_MESSAGE,SPANISH_REDIRECT_MESSAGE

logger = logging.getLogger("mutual-qualifier")

RunContext_T = RunContext[UserData]


@function_tool()
async def on_english_confirmed(context: RunContext_T):
    """Transfer back to previous agent when English is confirmed."""
    userdata = context.userdata

    if userdata.prev_agent:
        class_name = userdata.prev_agent.__class__.__name__.lower()

        from agents.registry import AgentRegistry
        return AgentRegistry.get_agent(class_name)

    # If previous agent is missing → go to ContactNameCollector
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("contactnamecollector")



@function_tool()
async def end_call(context: RunContext_T):
    """
    Ends the call when the caller confirms they speak a non-English language.
    Plays English or Spanish message based on detected caller language.
    """
    session = context.session
    userdata = context.userdata

    # Mark call ending reason
    userdata.call_ending_reason = "Non-English language detected and confirmed"

    # Determine language (default to English)
    caller_language = (userdata.language or "").lower().strip()

    name = userdata.customer_first_name or ""

    
    
    # Choose message based on detected language
    if caller_language == "spanish" or caller_language == "es":
        final_message = SPANISH_REDIRECT_MESSAGE
    else:
        name = userdata.customer_first_name or ""
        final_message = ENGLISH_MESSAGE.format(name=name)
    try:
        # Speak message
        await session.say(final_message, allow_interruptions=False)

        # End the call cleanly
        job_ctx = get_job_context()
        if job_ctx and job_ctx.room:
            await job_ctx.api.room.delete_room(
                api.DeleteRoomRequest(room=job_ctx.room.name)
            )

    except Exception as e:
        logger.error(f"Error in end_call tool: {e}")
        return f"Failed to end call properly: {e}"
