import logging
import re
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from agents.shared.user_data import UserData
from livekit.agents import get_job_context
from livekit import api

logger = logging.getLogger("emailcollector")
RunContext_T = RunContext[UserData]

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

@function_tool()
async def update_email(
    email: Annotated[str, Field(description="Contact email address")],
    context: RunContext_T
):
    logger.info("EmailCollector: update_email called")
    userdata = context.userdata
    email_str = email.strip()
    if not EMAIL_REGEX.match(email_str):
        logger.info("EmailCollector: invalid email format")
        return "invalid-email"

    userdata.customer_email = email_str
    logger.info(f"EmailCollector: stored email = {email_str}")
    return "Email stored."

@function_tool()
async def validate_email(context: RunContext_T):
    """Validates email and ends call with appropriate closing message based on TCPA consent.
    
    Flow:
    - IF email captured successfully OR not captured: Proceed to closing
    - Closing message varies based on TCPA consent status
    - End the call after delivering message
    """
    logger.info("EmailCollector: validate_email called")
    userdata = context.session.userdata
    email = getattr(userdata, "customer_email", None)
    tcpa_consent = getattr(userdata, "customer_tcpa_consent", False)

    # Log email capture status
    if email:
        logger.info(f"Email captured: {email}")
    else:
        logger.info("No email captured, proceeding to closing")

    # Determine closing message based on TCPA consent
    if tcpa_consent:
        closing_message = (
            "Thanks for your patience. It looks like all agents are with other callers right now. "
            "I've forwarded all the information you've provided me, and an agent should be reaching out "
            "to you at the contact number provided within one business day. You'll also receive product "
            "information and a Free Beneficiary Planner by mail within one to two weeks. "
            "Thank you again for your interest in Colonial Penn Life Insurance. Have a great day!"
        )
        logger.info("TCPA=Y: Closing with callback promise")
    else:
        closing_message = (
            "I've forwarded all the information you've provided me. You'll also receive product "
            "information and a Free Beneficiary Planner by mail within one to two weeks. "
            "Thank you again for your interest in Colonial Penn Life Insurance. Have a great day!"
        )
        logger.info("TCPA=N: Closing without callback promise")

    # Deliver closing message
    await context.session.say(
        closing_message,
        allow_interruptions=False
    )
    
    # Mark call as complete
    userdata.call_complete = True
    logger.info("Call completed - ending call")
    
    # End the call by deleting the room
    # try:
  
    #     if job_ctx and hasattr(job_ctx, 'room') and job_ctx.room:
    #         from livekit import api
    #         await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
    #             room=job_ctx.room.name
    #         ))
    #         logger.info(f"Room deleted: {job_ctx.room.name}")
    # except Exception as e:
    #     logger.error(f"Failed to delete room: {e}")

    job_ctx = get_job_context()
    try:
        if job_ctx and job_ctx.room:
            room_name = job_ctx.room.name
            
            # Disconnect from the room first
            await job_ctx.room.disconnect()
            
            # Then delete the room
            await job_ctx.api.room.delete_room(api.DeleteRoomRequest(
                room=room_name
            ))
            logger.info(f"Successfully deleted room: {room_name}")
    except Exception as e:
        logger.error(f"Failed to delete room: {e}")

@function_tool()
async def on_email_confirmed(context: RunContext_T):
    """Called when user confirms the email is correct.
    
    This handles two scenarios:
    1. Regular flow: Proceed to closing message and end call
    2. Update flow: Return to previous agent if email was being corrected mid-call
    """
    userdata = context.userdata
    userdata.email_confirmed = True
    
    logger.info(f"Email confirmed: {userdata.customer_email}")

    # Check if this was an update/correction flow (mid-call email change)
    if hasattr(userdata, 'customer_update_email') and userdata.customer_update_email:
        logger.info("Email update flow detected - returning to previous agent")
        userdata.customer_update_email = None
        
        # Return to the agent that initiated the email update
        if hasattr(userdata, 'prev_agent') and userdata.prev_agent:
            class_name = userdata.prev_agent.__class__.__name__.lower()
            userdata.prev_agent = None
            
            # Import BaseAgent to access _transfer_to_agent method
            from agents.shared.base_agent import BaseAgent
            base_agent = BaseAgent()
            return await base_agent._transfer_to_agent(class_name, context)
        
        # Fallback if prev_agent not set
        logger.warning("No prev_agent found in update flow, proceeding to end call")

    # Regular flow: Proceed to closing and end call
    logger.info("Regular flow - proceeding to end call")
    await validate_email(context)

@function_tool()
async def on_email_not_given(context: RunContext_T):
    """Called when user declines to provide email or email capture is unsuccessful.
    Enforces 2-attempt rule before proceeding to TCPA-aware closing message."""
    userdata = context.userdata

    # Initialize attempt counter if not exists
    if not hasattr(userdata, 'email_collection_attempts'):
        userdata.email_collection_attempts = 0

    # Increment attempt counter
    userdata.email_collection_attempts += 1
    current_attempt = userdata.email_collection_attempts

    logger.info(f"Email not provided - Attempt {current_attempt}/2")

    # If less than 2 attempts, ask again
    if current_attempt < 2:
        logger.info(f"Attempt {current_attempt} - asking for email again")
        await context.session.say(
            "I'm sorry, would you like to optionally provide a contact email address?",
            allow_interruptions=True
        )
        return None  # Stay in EmailCollector agent

    # After 2 attempts, say "Thank you" and proceed to closing message
    logger.info("2 attempts completed - saying Thank you, then proceeding to TCPA-aware closing message")
    userdata.customer_email = None

    # Say "Thank you" before proceeding to closing
    await context.session.say(
        "Thank you.",
        allow_interruptions=False
    )

    # Proceed to validate_email which will handle the TCPA-aware closing message and end call
    await validate_email(context)

