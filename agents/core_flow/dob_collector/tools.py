import logging
import re
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from agents.shared.user_data import UserData
from agents.registry import AgentRegistry
from datetime import datetime

logger = logging.getLogger("dobcollector")
RunContext_T = RunContext[UserData]


@function_tool()
async def update_dob(
    dob: Annotated[str, Field(description="The formatted date of birth as MM/DD/YYYY. You must interpret what the user says and format it as MM/DD/YYYY before passing")],
    context: RunContext_T,
):
    """
    Store the customer's date of birth.
    
    CRITICAL: You must INTERPRET and FORMAT the user's response as MM/DD/YYYY.
    
    Examples:
    - User says "May 10th 1972" → pass "05/10/1972"
    - User says "January 5 1965" → pass "01/05/1965"  
    - User says "12 25 1980" → pass "12/25/1980"
    - User says "March third nineteen sixty" → pass "03/03/1960"
    
    The function expects EXACTLY the format MM/DD/YYYY with slashes.
    """

    userdata = context.userdata
    user_msg = dob.strip()
    logger.info(f"DOBCollector: Raw input: {user_msg}")

    # Initialize retry counter if it doesn't exist
    if not hasattr(userdata, 'dob_retry_count'):
        userdata.dob_retry_count = 0

    # --- STEP 1: Clean ASR noise ---
    cleaned = re.sub(r"[^\d]", "", user_msg)
    logger.info(f"DOBCollector: Digits extracted: {cleaned}")

    # We need at least 8 digits → MMDDYYYY
    if len(cleaned) < 8:
        userdata.dob_retry_count += 1
        logger.warning(f"DOBCollector: Insufficient digits. Retry count: {userdata.dob_retry_count}")
        
        if userdata.dob_retry_count >= 3:
            logger.info("DOB attempt limit reached → calling on_dob_not_given()")
            await context.session.say(
                "I'm having trouble getting your complete date of birth.",
                allow_interruptions=False
            )
            return await on_dob_not_given(context)
        
        # Give progressively more explicit instructions
        if userdata.dob_retry_count == 1:
            return "I need the complete date including the year. Please say the month, day, and full four-digit year."
        else:
            return "Please say your full date of birth including the year. For example, say 'September 2, 1960' or '09/02/1960'."

    # --- STEP 2: Extract month, day, year from digits ---
    # Handle extra digits by taking first 8
    if len(cleaned) > 8:
        logger.warning(f"DOBCollector: Too many digits ({len(cleaned)}), truncating to first 8")
        cleaned = cleaned[:8]
    
    month = cleaned[0:2]
    day   = cleaned[2:4]
    year  = cleaned[4:8]

    # Fix 2-digit year → convert logically
    if len(year) == 2:
        yr = int(year)
        year = "19" + year if yr > 30 else "20" + year
    elif len(year) < 4:
        userdata.dob_retry_count += 1
        logger.error(f"DOBCollector: Invalid year length ({len(year)}). Retry count: {userdata.dob_retry_count}")
        
        if userdata.dob_retry_count >= 3:
            await context.session.say(
                "I'm having trouble getting your complete date of birth.",
                allow_interruptions=False
            )
            return await on_dob_not_given(context)
        
        return "That date doesn't seem valid. Please say the month, day, and full four-digit year. For example, September 2, 1960."

    logger.info(f"DOBCollector: Parsed → M:{month} D:{day} Y:{year}")

    # --- STEP 3: Validate and normalize ---
    try:
        dob_dt = datetime(int(year), int(month), int(day))
        normalized = dob_dt.strftime("%Y-%m-%d")
    except ValueError as e:
        userdata.dob_retry_count += 1
        logger.error(f"DOBCollector: Invalid DOB → {e}. Retry count: {userdata.dob_retry_count}")
        
        if userdata.dob_retry_count >= 3:
            logger.warning("DOB attempt limit reached after invalid date")
            await context.session.say(
                "I'm having trouble getting your complete date of birth.",
                allow_interruptions=False
            )
            return await on_dob_not_given(context)
        
        # Give helpful error message based on the specific error
        error_msg = str(e).lower()
        if "day is out of range" in error_msg or "month" in error_msg:
            return f"That date doesn't exist. Please provide a valid date of birth. For example, September 2, 1960."
        else:
            return "That date doesn't seem valid. Please say the month, day, and full four-digit year. For example, September 2, 1960."
    except Exception as e:
        userdata.dob_retry_count += 1
        logger.error(f"DOBCollector: Unexpected error → {e}. Retry count: {userdata.dob_retry_count}")
        
        if userdata.dob_retry_count >= 3:
            await context.session.say(
                "I'm having trouble getting your complete date of birth.",
                allow_interruptions=False
            )
            return await on_dob_not_given(context)
        
        return "That date doesn't seem valid. Please say the month, day, and full four-digit year. For example, September 2, 1960."

    # --- STEP 4: Validate age range (reasonable bounds) ---
    today = datetime.today()
    age = (
        today.year
        - dob_dt.year
        - ((today.month, today.day) < (dob_dt.month, dob_dt.day))
    )
    
    # Check if age is reasonable (typically 18-120 for insurance)
    if age < 0 or age > 120:
        userdata.dob_retry_count += 1
        logger.error(f"DOBCollector: Age out of range ({age}). Retry count: {userdata.dob_retry_count}")
        
        if userdata.dob_retry_count >= 3:
            await context.session.say(
                "I'm having trouble getting your complete date of birth.",
                allow_interruptions=False
            )
            return await on_dob_not_given(context)
        
        if age < 0:
            return "That date is in the future. Please provide your actual date of birth."
        else:
            return "That date doesn't seem right. Please say the month, day, and full four-digit year. For example, September 2, 1960."

    # --- STEP 5: Store the DOB ---
    userdata.customer_date_of_birth = normalized
    userdata.customer_age = age

    # Reset retry counter on success
    userdata.dob_retry_count = 0

    logger.info(f"DOBCollector: Final DOB stored: {normalized}, Age: {age}")

    return f"Thank you. I have your date of birth as {dob_dt.strftime('%B %d, %Y')}."


@function_tool()
async def validate_dob(context: RunContext_T):
    """Validate and confirm the date of birth with the user."""
    from .prompts import (
        DOB_CONFIRMATION_SELF_MESSAGE,
        DOB_CONFIRMATION_OTHER_MESSAGE,
        DOB_MISSING_SELF_MESSAGE,
        DOB_MISSING_OTHER_MESSAGE
    )

    userdata = context.session.userdata
    dob = getattr(userdata, 'customer_date_of_birth', None)
    caller_for_self = getattr(userdata, "customer_calling_for_self", None)

    if not dob:
        logger.error("validate_dob called but no DOB found")
        if caller_for_self is False:
            prompt = DOB_MISSING_OTHER_MESSAGE
        else:
            prompt = DOB_MISSING_SELF_MESSAGE
        await context.session.say(prompt, allow_interruptions=True)
        return None

    dob_dt = datetime.strptime(dob, "%Y-%m-%d")
    formatted_dob = dob_dt.strftime('%B %d, %Y')

    if caller_for_self is False:
        prompt = DOB_CONFIRMATION_OTHER_MESSAGE.format(dob=formatted_dob)
    else:
        prompt = DOB_CONFIRMATION_SELF_MESSAGE.format(dob=formatted_dob)

    await context.session.say(prompt, allow_interruptions=True)

    return None


@function_tool()
async def on_dob_confirmed(context: RunContext_T):
    """Called when user confirms the date of birth is correct."""
    userdata = context.userdata
    userdata.dob_confirmed = True
    
    # Reset retry counter
    userdata.dob_retry_count = 0
    
    logger.info(f"DOB confirmed: {userdata.customer_date_of_birth}, Age: {userdata.customer_age}")

    # Check if this was an update/correction flow (mid-call DOB change)
    if getattr(userdata, 'customer_update_dob', False):
        logger.info("DOB update flow detected - returning to previous agent")
        userdata.customer_update_dob = None
        
        # Return to the agent that initiated the DOB update
        if userdata.prev_agent:
            class_name = userdata.prev_agent.__class__.__name__.lower()
            userdata.prev_agent = None
            
            from agents.shared.base_agent import BaseAgent
            base_agent = BaseAgent()
            return await base_agent._transfer_to_agent(class_name, context)
        
        logger.warning("No prev_agent found in update flow, proceeding to gender collector")
        return AgentRegistry.get_agent("gendercollector")

    # Regular flow: Proceed to gender collection
    logger.info("Regular flow - proceeding to gender collector")
    return AgentRegistry.get_agent("gendercollector")


@function_tool()
async def on_dob_incorrect(context: RunContext_T) -> None:
    """Called when user says the DOB is incorrect."""
    logger.info("User indicated DOB is incorrect - requesting new DOB")
    
    # Reset the retry counter when user explicitly says it's wrong
    userdata = context.userdata
    userdata.dob_retry_count = 0
    
    await context.session.say(
        "I'm sorry, let me try again. Please provide your complete date of birth including the year.",
        allow_interruptions=True
    )
    
    return None

@function_tool()
async def on_dob_not_confirmed(context: RunContext_T):
    """Called when user does not confirm the DOB after being asked."""
    userdata = context.userdata
    
    logger.info("User did not confirm DOB, moving to SaveDOBCollector for second attempt")
    
    # Don't say anything, just transfer silently to SaveDOBCollector
    return AgentRegistry.get_agent("savedobcollector")


@function_tool()
async def handle_presence_acknowledgment(context: RunContext_T):
    """Called when user responds to 'Are you still there?' - repeats the last DOB question."""
    userdata = context.userdata
    
    # Clear the silence check flag
    if hasattr(userdata, 'silence_check_asked'):
        userdata.silence_check_asked = False
        logger.info("Clearing silence_check_asked flag and repeating last question")
    
    # Check if we were waiting for DOB confirmation
    dob = getattr(userdata, 'customer_date_of_birth', None)
    if dob:
        # We have a DOB stored, so we were waiting for confirmation
        dob_dt = datetime.strptime(dob, "%Y-%m-%d")
        formatted_dob = dob_dt.strftime('%B %d, %Y')
        
        caller_for_self = getattr(userdata, "customer_calling_for_self", True)
        if caller_for_self:
            await context.session.say(
                f"Just to confirm, your date of birth is {formatted_dob}. Is that correct?",
                allow_interruptions=True
            )
        else:
            await context.session.say(
                f"Just to confirm, the date of birth is {formatted_dob}. Is that correct?",
                allow_interruptions=True
            )
    else:
        # No DOB stored yet, so repeat the initial question
        caller_for_self = getattr(userdata, "customer_calling_for_self", True)
        if caller_for_self:
            await context.session.say(
                "May I please have your date of birth?",
                allow_interruptions=True
            )
        else:
            await context.session.say(
                "May I please have the date of birth of the person you are looking to insure?",
                allow_interruptions=True
            )
    
    return None

@function_tool()
async def on_dob_not_given(context: RunContext_T):
    """Called when user explicitly refuses or cannot provide DOB after max attempts."""
    userdata = context.userdata
    userdata.customer_date_of_birth = None
    userdata.customer_age = None
    
    # Reset retry counter
    userdata.dob_retry_count = 0
    
    logger.info("User could not provide DOB after attempts, moving to SaveDOBCollector for second attempt")
    # Don't say anything, just transfer silently to SaveDOBCollector
    return AgentRegistry.get_agent("savedobcollector")
