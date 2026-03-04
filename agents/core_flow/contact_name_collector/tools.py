import logging
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents import get_job_context
from livekit import api
from livekit.agents.voice import RunContext
from agents.shared.user_data import UserData

logger = logging.getLogger("mutual-qualifier")

RunContext_T = RunContext[UserData]

@function_tool()
async def check_transcription_confidence(context: RunContext_T) -> str:
    """Check the confidence level of the last transcription to determine if spell-back confirmation is needed"""
    try:
        chat_ctx = context.session.current_agent.chat_ctx
        logger.info("Checking transcription confidence from chat context")

        for item in reversed(chat_ctx.items):
            if (item.type == "message" and 
                item.role == "user" and 
                hasattr(item, 'transcript_confidence') and 
                item.transcript_confidence is not None):

                confidence = item.transcript_confidence
                logger.info(f"Transcript confidence found: {confidence}")

                if confidence >= 0.8:
                    logger.info(f"High confidence: {confidence} >= 0.8")
                    return "high_confidence"
                else:
                    logger.info(f"Low confidence: {confidence} < 0.8")
                    return "low_confidence"

        logger.info("No transcript confidence present; defaulting to low_confidence")
        return "low_confidence"

    except Exception as e:
        logger.error(f"Error in check_transcription_confidence: {e}")
        return "low_confidence"


@function_tool()
async def update_first_name(
    customer_first_name: Annotated[str, Field(description="The customer's first name")],
    context: RunContext_T,
) -> str:
    """Use this tool whenever the caller gives a first name OR corrects their previously given first name."""
    logger.info(f"Updating first name to: {customer_first_name}")

    userdata = context.userdata
    userdata.customer_first_name = customer_first_name

    return f"The first name is updated to {customer_first_name}"


@function_tool()
async def update_last_name(
    customer_last_name: Annotated[str, Field(description="The customer's last name")],
    context: RunContext_T,
) -> str:
    """Use this tool whenever the caller gives a last name OR corrects their previously given last name."""
    logger.info(f"Updating last name to: {customer_last_name}")

    userdata = context.userdata
    userdata.customer_last_name = customer_last_name

    return f"Last name updated to {customer_last_name}"


@function_tool()
async def on_contact_name_confirmed(context: RunContext_T):
    """Transition to greeting agent after names are collected"""
    userdata = context.userdata

    logger.info("Contact name confirmation triggered")

    if not userdata.customer_first_name or not userdata.customer_last_name:
        logger.info("Contact name incomplete; requesting user to provide missing details")
        return "Please provide your first name and last name first."

    if userdata.customer_update_name_flow:
        logger.info("Returning to previous agent due to update_name_flow flag")
        userdata.customer_update_name_flow = None

        if userdata.prev_agent:
            class_name = userdata.prev_agent.__class__.__name__.lower()
            logger.info(f"Transferring back to previous agent: {class_name}")

            userdata.prev_agent = None
            from agents.shared.base_agent import BaseAgent
            base_agent = BaseAgent()
            return await base_agent._transfer_to_agent(class_name, context)

        from agents.registry import AgentRegistry
        logger.info("No previous agent; redirecting to zipcodecapture")
        return AgentRegistry.get_agent("zipcodecapture")

    from agents.registry import AgentRegistry
    logger.info("Names collected successfully; moving to zipcodecapture")
    return AgentRegistry.get_agent("zipcodecapture")


@function_tool()
async def on_contact_name_not_given(context: RunContext_T):
    """
    Triggered when the caller refuses or fails to provide
    first name or last name or provides invalid names.
    """
    userdata = context.userdata

    # Increment refusal count
    userdata.customer_name_refusal_count = (
        userdata.customer_name_refusal_count or 0
    ) + 1

    logger.info(
        f"Customer refused name. Attempt #{userdata.customer_name_refusal_count}"
    )

    # === FIRST REFUSAL → ASK AGAIN ===
    if userdata.customer_name_refusal_count == 1:
        await context.session.say(
            "To continue, I’ll need both your first and last name. "
            "Could you please provide that now?",
            allow_interruptions=True,
        )
        return

    # === SECOND REFUSAL → END CALL ===
    logger.info("Second refusal received. Ending call.")

    userdata.call_ending_reason = "Customer refused to provide contact name twice"
    logger.info(
        "Call ending reason: Customer refused to provide contact name twice"
    )

    await context.session.say(
        "Unfortunately, it does not look like I will be able to assist you today. If you have questions at a later time, please call me back at 877-316-1070 and I will be happy to assist you. Thanks for speaking with me. Have a great day",
        allow_interruptions=True,
    )

    # === ROOM CLEANUP (same as agent.py) ===
    job_ctx = get_job_context()
    try:
        if job_ctx and job_ctx.room:
            room_name = job_ctx.room.name

            await job_ctx.room.disconnect()
            await job_ctx.api.room.delete_room(
                api.DeleteRoomRequest(room=room_name)
            )

            logger.info(f"Successfully deleted room: {room_name}")
    except Exception as e:
        logger.error(f"Failed to delete room: {e}")


@function_tool()
async def on_contact_name_invalid(context: RunContext_T):
    """
    Triggered when the caller provides an invalid first name or last name
    (numbers, symbols, gibberish, etc.).
    """
    userdata = context.userdata

    # Increment invalid-attempt count
    userdata.customer_name_invalid_count = (
        userdata.customer_name_invalid_count or 0
    ) + 1

    logger.info(
        f"Customer provided invalid name. Attempt #{userdata.customer_name_invalid_count}"
    )

    # === FIRST INVALID → ASK AGAIN ===
    if userdata.customer_name_invalid_count == 1:
        await context.session.say(
            "I’m sorry, but the name you provided doesn’t seem to be valid. "
            "Could you please provide your first and last name?",
            allow_interruptions=True,
        )
        return

    # === SECOND INVALID → END CALL ===
    logger.info("Second invalid name received. Ending call.")

    userdata.call_ending_reason = (
        "Customer provided invalid contact name twice"
    )
    logger.info(
        "Call ending reason: Customer provided invalid contact name twice"
    )

    await context.session.say(
        "Unfortunately, it does not look like I will be able to assist you today. "
        "If you have questions at a later time, please call me back at 877-316-1070 "
        "and I will be happy to assist you. Thanks for speaking with me. "
        "Have a great day.",
        allow_interruptions=True,
    )

    # === ROOM CLEANUP (same as agent.py) ===
    job_ctx = get_job_context()
    try:
        if job_ctx and job_ctx.room:
            room_name = job_ctx.room.name

            await job_ctx.room.disconnect()
            await job_ctx.api.room.delete_room(
                api.DeleteRoomRequest(room=room_name)
            )

            logger.info(f"Successfully deleted room: {room_name}")
    except Exception as e:
        logger.error(f"Failed to delete room: {e}")
        

