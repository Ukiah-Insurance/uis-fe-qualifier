import logging
import phonenumbers
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from agents.shared.user_data import UserData
from phonenumbers import PhoneNumberFormat

logger = logging.getLogger("mutual-qualifier")

RunContext_T = RunContext[UserData]

@function_tool()
async def update_phone(
    phone: Annotated[str, Field(description="The customer's phone number")],
    context: RunContext_T,
) -> str:
    """Called when the user provides their phone number."""
    logger.info("🔧 TOOL CALLED: update_phone")
    userdata = context.userdata
    
    try:
        # Parse the phone number to E.164 format
        parsed_number = phonenumbers.parse(phone, "US")
        if not phonenumbers.is_valid_number(parsed_number):
            logger.warning(f"Invalid phone number: {phone}")
            
            # Check if this is a mid-call update
            if getattr(userdata, 'customer_update_phone_number', False):
                logger.info("Mid-call phone update failed → proceeding to next agent")
                userdata.customer_update_phone_number = False  # Clear flag
                # Go to NEXT agent in flow (not previous)
                from agents.registry import AgentRegistry
                return AgentRegistry.get_agent("callbackpermission")
            else:
                logger.info("Phone collection invalid → going to SavePhoneNumberCollector")
                from agents.registry import AgentRegistry
                return AgentRegistry.get_agent("savephonenumbercollector")
        
        # Valid phone number - store it
        e164_phone = phonenumbers.format_number(parsed_number, PhoneNumberFormat.E164)
        ten_digit_number = e164_phone[2:]  # Remove the +1 country code prefix
        userdata.customer_phone = ten_digit_number
        userdata.customer_phone_number = True  # Mark as collected
        logger.info(f"✅ Stored valid phone number: {ten_digit_number}")
        
        # Clear update flag if it was set
        if getattr(userdata, 'customer_update_phone_number', False):
            userdata.customer_update_phone_number = False
            logger.info("Mid-call phone update successful")

        return f"Phone number stored: {ten_digit_number}"

    except phonenumbers.NumberParseException as e:
        logger.error(f"Error parsing phone number: {e}")
        
        # Check if this is a mid-call update
        if getattr(userdata, 'customer_update_phone_number', False):
            logger.info("Mid-call phone update failed → proceeding to next agent")
            userdata.customer_update_phone_number = False  # Clear flag
            # Go to NEXT agent in flow
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent("callbackpermission")
        else:
            logger.info("Phone collection failed → going to SavePhoneNumberCollector")
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent("savephonenumbercollector")

@function_tool()
async def confirm_ani_as_phone(context: RunContext_T):
    """Use this tool when caller confirms Customer ANI is the best contact number"""
    logger.info("🔧 TOOL CALLED: confirm_ani_as_phone")
    userdata = context.userdata
    
    # Use the ANI as the phone number directly
    if userdata.customer_ani and userdata.customer_ani.strip():
        ani = userdata.customer_ani.strip()
        # Clean and validate ANI
        cleaned_ani = ''.join(filter(str.isdigit, ani))
        if len(cleaned_ani) == 10:
            userdata.customer_phone = cleaned_ani
            userdata.customer_phone_number = True
            logger.info(f"ANI confirmed as phone number: {cleaned_ani}")
            # After phone confirmed, go to transfer permission
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent("callbackpermission")
        else:
            # ANI is not valid, ask for phone number normally
            from ..phone_number_collector.prompts import PHONE_RETRY_MESSAGE
            await context.session.say(PHONE_RETRY_MESSAGE, allow_interruptions=False)
            return
    else:
        # No ANI available, ask for phone number normally
        from ..phone_number_collector.prompts import PHONE_RETRY_MESSAGE
        await context.session.say(PHONE_RETRY_MESSAGE, allow_interruptions=False)
        return

@function_tool()
async def validate_phone_number(context: RunContext_T):
    logger.info("🔧 TOOL CALLED: validate_phone_number")
    userdata = context.session.userdata

    # If user just updated phone number mid-flow,
    # DO NOT overwrite it using transcript or AI extraction.
    if getattr(userdata, "customer_update_phone_number", False):
        phone = userdata.customer_phone
        logger.info(f"Using updated phone number: {phone}")
    else:
        phone = None
        if getattr(userdata, "customer_transcript_phone", None):
            phone = userdata.customer_transcript_phone
            logger.info(f"extracted phone number using python library: {phone}")

        if not phone:
            phone = userdata.customer_phone
            logger.info(f"extracted phone number using AI: {phone}")

        userdata.customer_phone = phone  # safe now

    

    from ..save_phone_number_collector.prompts import PHONE_CONFIRMATION_MESSAGE
    await context.session.say(
        PHONE_CONFIRMATION_MESSAGE.format(phone=phone),
        allow_interruptions=False
    )


@function_tool()
async def on_phone_number_confirmed(context: RunContext_T):
    """Phone confirmed - go to transfer permission"""
    logger.info("🔧 TOOL CALLED: on_phone_number_confirmed")
    context.userdata.customer_phone_number = True
    # After phone collection, proceed to callback permission
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("callbackpermission")

@function_tool()
async def on_phone_number_not_given(context: RunContext_T):
    """Phone not given or refused - transfer to save phone collector"""
    logger.info("🔧 TOOL CALLED: on_phone_number_not_given")
    userdata = context.userdata
    
    # Check if this is a mid-call update refusal
    if getattr(userdata, 'customer_update_phone_number', False):
        logger.info("Mid-call phone update refused → proceeding to next agent")
        userdata.customer_update_phone_number = False  # Clear flag
        from agents.registry import AgentRegistry
        return AgentRegistry.get_agent("callbackpermission")
    
    # Normal flow - go to save phone collector
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("savephonenumbercollector")

