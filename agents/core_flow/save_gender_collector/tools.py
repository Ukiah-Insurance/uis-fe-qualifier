import logging
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from datetime import datetime

from agents.shared.user_data import UserData
from agents.registry import AgentRegistry

logger = logging.getLogger("savegendercollector")

RunContext_T = RunContext[UserData]

# Import eligibility functions from gender_collector
from agents.core_flow.gender_collector.tools import (
    check_age_eligibility,
    calculate_age_from_dob,
    update_customer_eligible_flag
)

@function_tool()
async def update_save_gender(
    gender: Annotated[str, Field(description="Pass 'm' for male, 'f' for female, or 'n' for non-binary/other. INTERPRET the response first")],
    context: RunContext_T
):
    """
    Store the customer's gender (second attempt).
    
    Pass ONLY 'm', 'f', or 'n' based on interpretation.
    """
    logger.info("SaveGenderCollector: update_save_gender called")
    userdata = context.userdata
    
    user_input = gender.strip().lower()
    logger.info(f"SaveGenderCollector: Raw input: '{user_input}'")
    
    if user_input == "m":
        userdata.customer_gender = "M"
        logger.info("✅ Stored gender = Male")
        return "Gender stored as male."
        
    elif user_input == "f":
        userdata.customer_gender = "F"
        logger.info("✅ Stored gender = Female")
        return "Gender stored as female."
        
    elif user_input == "n":
        # Non-binary - store and say thank you
        userdata.customer_gender = "N"
        logger.info("✅ Non-binary gender identified")
        
        await context.session.say("Thank you!", allow_interruptions=False)
        
        # Immediately check eligibility and route
        return await check_eligibility_and_route(context)
    
    else:
        # Unrecognized - treat as not provided
        logger.warning(f"SaveGenderCollector: Unrecognized input '{user_input}'")
        return await on_save_gender_not_provided(context)


@function_tool()
async def validate_save_gender(context: RunContext_T):
    """Validate and confirm the gender."""
    logger.info("SaveGenderCollector: validate_save_gender called")
    
    userdata = context.userdata
    gender = getattr(userdata, "customer_gender", None)
    
    if not gender or gender in ["N", "U"]:
        # Non-binary or undefined - skip validation
        return await check_eligibility_and_route(context)
    
    spoken_gender = {
        "M": "male",
        "F": "female"
    }.get(gender, "unspecified")
    
    # Check if caller is calling for self or someone else
    calling_for_self = getattr(userdata, "customer_calling_for_self", True)
    
    if calling_for_self:
        confirmation_prompt = f"So your gender is {spoken_gender}, correct?"
    else:
        confirmation_prompt = f"So their gender is {spoken_gender}, correct?"
    
    await context.session.say(
        confirmation_prompt,
        allow_interruptions=True
    )
    
    return None


@function_tool()
async def on_save_gender_confirmed(context: RunContext_T):
    """Called when gender is confirmed."""
    logger.info("SaveGenderCollector: on_save_gender_confirmed called")
    
    userdata = context.userdata
    userdata.gender_confirmed = True
    
    return await check_eligibility_and_route(context)


@function_tool()
async def on_save_gender_not_confirmed(context: RunContext_T):
    """Called when gender is not confirmed - proceed anyway."""
    logger.info("SaveGenderCollector: on_save_gender_not_confirmed called")
    
    userdata = context.userdata
    userdata.gender_confirmed = False
    # Still proceed with what we have
    
    return await check_eligibility_and_route(context)


@function_tool()
async def on_save_gender_not_provided(context: RunContext_T):
    """Called when gender is not provided or unrecognizable."""
    logger.info("SaveGenderCollector: on_save_gender_not_provided called")
    
    userdata = context.userdata
    userdata.customer_gender = "U"  # Unknown
    userdata.gender_confirmed = False
    
    # Say acknowledgment
    await context.session.say(
        "No problem, we can continue without the gender information.",
        allow_interruptions=False
    )
    
    return await check_eligibility_and_route(context)


@function_tool()
async def handle_presence_acknowledgment(context: RunContext_T):
    """Called when user responds to 'Are you still there?' - repeats the last gender question."""
    userdata = context.userdata
    
    # Clear the silence check flag
    if hasattr(userdata, 'silence_check_asked'):
        userdata.silence_check_asked = False
        logger.info("SaveGenderCollector: Clearing silence_check_asked flag and repeating last question")
    
    # Check if we have a gender to confirm
    gender = getattr(userdata, 'customer_gender', None)
    if gender and gender in ["M", "F"]:
        # We have gender stored, so we were waiting for confirmation
        await validate_save_gender(context)
    else:
        # No gender stored yet, repeat the initial question
        calling_for_self = getattr(userdata, "customer_calling_for_self", True)
        if calling_for_self:
            await context.session.say(
                "Let me try one more time. May I know your gender?",
                allow_interruptions=True
            )
        else:
            await context.session.say(
                "Let me try one more time. May I know the gender of the person you're looking to insure?",
                allow_interruptions=True
            )
    
    return None


async def check_eligibility_and_route(context: RunContext_T):
    """Check eligibility and route to appropriate agent."""
    userdata = context.userdata
    
    # Calculate age if needed
    age = getattr(userdata, "customer_age", None)
    dob = getattr(userdata, "customer_date_of_birth", None)
    
    if age is None and dob:
        age = calculate_age_from_dob(dob)
        if age is not None:
            userdata.customer_age = age
    
    # Check age eligibility
    if age is None:
        userdata.customer_valid_age = None
    else:
        state = getattr(userdata, "customer_state", None)
        gender = getattr(userdata, "customer_gender", None)
        
        eligible = check_age_eligibility(
            state or "DEFAULT",
            age,
            gender if state and gender and gender in ["M", "F"] else None
        )
        
        userdata.customer_valid_age = eligible
    
    # Update overall eligibility
    logger.info("=" * 60)
    logger.info("ELIGIBILITY CHECK (SaveGenderCollector):")
    logger.info(f"  customer_state: {getattr(userdata, 'customer_state', 'NOT SET')}")
    logger.info(f"  customer_state_valid: {getattr(userdata, 'customer_state_valid', 'NOT SET')}")
    logger.info(f"  customer_age: {getattr(userdata, 'customer_age', 'NOT SET')}")
    logger.info(f"  customer_valid_age: {getattr(userdata, 'customer_valid_age', 'NOT SET')}")
    logger.info(f"  customer_tcpa_consent: {getattr(userdata, 'customer_tcpa_consent', 'NOT SET')}")
    logger.info(f"  customer_gender: {getattr(userdata, 'customer_gender', 'NOT SET')}")
    logger.info("=" * 60)
    
    update_customer_eligible_flag(userdata)
    
    logger.info(f"FINAL customer_eligible result: {userdata.customer_eligible}")
    
    # Route based on eligibility
    if userdata.customer_eligible is True:
        logger.info("✅ ELIGIBLE → transferpermissionagent")
        return AgentRegistry.get_agent("transferpermissionagent")
    else:
        logger.info("❌ NOT eligible → addresscollector")
        return AgentRegistry.get_agent("addresscollector")