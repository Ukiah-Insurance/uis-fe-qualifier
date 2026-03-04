import logging
import phonenumbers
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from livekit.agents import get_job_context
from livekit import api
from agents.shared.user_data import UserData
from phonenumbers import PhoneNumberFormat

logger = logging.getLogger("mutual-qualifier")

RunContext_T = RunContext[UserData]

@function_tool()
async def save_update_phone(
    phone: Annotated[str, Field(description="The customer's phone number")],
    context: RunContext_T,
) -> str:
    """
    Called when the user provides their phone number in save flow - final attempt.
    If invalid, sets TCPA consent to False and proceeds to DOB collector.
    """
    logger.info("🔧 TOOL CALLED: save_update_phone (SavePhoneNumberCollector)")
    userdata = context.userdata
    
    try:
        # Parse the phone number to E.164 format
        parsed_number = phonenumbers.parse(phone, "US")
        if not phonenumbers.is_valid_number(parsed_number):
            logger.warning(f"Invalid phone in save flow: {phone} - proceeding to DOB collector")
            # Invalid phone - set flags and proceed to DOB collector
            userdata.customer_phone_number = False
            userdata.customer_tcpa_consent = False  # No valid phone = no callback consent
            logger.info("Setting customer_tcpa_consent = False (no valid phone provided)")
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent("dobcollector")
        
        # Valid phone number - store it
        e164_phone = phonenumbers.format_number(parsed_number, PhoneNumberFormat.E164)
        ten_digit_number = e164_phone[2:]  # Remove the +1 country code prefix
        userdata.customer_phone = ten_digit_number
        userdata.customer_phone_number = True  # Mark as collected
        logger.info(f"✅ Stored valid phone in save flow: {ten_digit_number}")

        return f"Phone number stored: {ten_digit_number}"

    except phonenumbers.NumberParseException as e:
        logger.error(f"Error parsing phone in save flow: {e} - proceeding to DOB collector")
        # Parse error - set flags and proceed to DOB collector
        userdata.customer_phone_number = False
        userdata.customer_tcpa_consent = False  # No valid phone = no callback consent
        logger.info("Setting customer_tcpa_consent = False (phone parse error)")
        from agents.registry import AgentRegistry
        return AgentRegistry.get_agent("dobcollector")

@function_tool()
async def validate_phone_number(context: RunContext_T):
    logger.info("🔧 TOOL CALLED: save_validate_phone_number")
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

    from .prompts import PHONE_CONFIRMATION_MESSAGE
    await context.session.say(
        PHONE_CONFIRMATION_MESSAGE.format(phone=phone),
        allow_interruptions=False
    )


@function_tool()
async def on_phone_number_confirmed(context: RunContext_T):
    """Phone confirmed - route appropriately based on context"""
    logger.info("🔧 TOOL CALLED: save_on_phone_number_confirmed")
    
    userdata = context.userdata
    userdata.customer_phone_number = True

    # Check if this was a mid-call phone update
    if getattr(userdata, "customer_update_phone_number", False):
        logger.info("Phone update confirmed. Returning to previous agent.")
        
        userdata.customer_update_phone_number = False  # Reset flag
        
        # Get the previous agent
        prev_agent = getattr(userdata, "prev_agent", None)
        if prev_agent:  
            prev_agent_name = prev_agent.__class__.__name__.lower()
            userdata.prev_agent = None  # Clear it
            
            logger.info(f"Routing back to: {prev_agent_name}")
            
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent(prev_agent_name)
        else:
            logger.warning("customer_update_phone_number was True but prev_agent was not set. Defaulting to callback permission.")
    
    # Normal save flow: proceed to callback permission
    logger.info("Phone confirmed in save flow. Proceeding to callback permission.")
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("callbackpermission")

@function_tool()
async def on_phone_number_not_given(context: RunContext_T):
    """Phone explicitly refused in save flow - set flags and proceed to DOB collector"""
    logger.info("🔧 TOOL CALLED: save_on_phone_number_not_given (save flow)")
    
    userdata = context.userdata
    
    # Set flags when phone is refused
    userdata.customer_phone_number = False
    userdata.customer_tcpa_consent = False  # No phone = no callback consent
    logger.info("Phone refused - setting customer_phone_number=False, customer_tcpa_consent=False")
    
    # Proceed to DOB collector
    logger.info("Phone not given in save flow. Proceeding to DOB collector.")
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("dobcollector")


