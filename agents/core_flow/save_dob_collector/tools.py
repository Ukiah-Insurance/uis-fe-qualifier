import logging
from datetime import datetime, timedelta
from dateutil import parser
from livekit.agents.llm import function_tool
from livekit.agents.voice import Agent, RunContext
from agents.shared.user_data import UserData
from typing import Optional

logger = logging.getLogger("mutual-qualifier")
RunContext_T = RunContext[UserData]

@function_tool()
async def update_save_dob(
    context: RunContext_T,
    dob: str,
) -> str:
    """
    Update the customer's date of birth in userdata.
    Parse and normalize the date, calculate age.
    
    Args:
        context: The current run context
        dob: The date of birth string provided by the customer
    
    Returns:
        Confirmation message
    """
    userdata = context.userdata
    
    try:
        # Parse the DOB
        dob_date = parser.parse(dob)
        
        # Normalize to MM/DD/YYYY format
        normalized_dob = dob_date.strftime("%m/%d/%Y")
        
        # Calculate age
        today = datetime.today()
        age = today.year - dob_date.year
        
        # Adjust if birthday hasn't occurred this year
        if (today.month, today.day) < (dob_date.month, dob_date.day):
            age -= 1
        
        # Update userdata
        userdata.customer_dob = normalized_dob
        userdata.customer_age = age
        
        logger.info(f"SaveDOBCollector: Updated DOB to {normalized_dob}, Age: {age}")
        return f"DOB stored: {normalized_dob}"
        
    except Exception as e:
        logger.error(f"SaveDOBCollector: Failed to parse DOB {dob}: {e}")
        return f"Could not parse the date. Please provide it in a format like 'January 15, 1980' or '01/15/1980'."

@function_tool()
async def validate_save_dob(
    context: RunContext_T,
) -> None:
    """
    Read back the stored DOB and ask for confirmation.
    This should be called after update_save_dob.
    
    Args:
        context: The current run context
    """
    userdata = context.userdata
    
    # Get the stored DOB
    dob = getattr(userdata, 'customer_dob', None)
    
    if not dob:
        logger.error("validate_save_dob called but no DOB found in userdata")
        
        # Check if caller is calling for self or someone else
        calling_for_self = getattr(userdata, "customer_calling_for_self", True)
        
        if calling_for_self:
            await context.session.say(
                "I don't have your date of birth yet. Could you please provide it?",
                allow_interruptions=True
            )
        else:
            await context.session.say(
                "I don't have their date of birth yet. Could you please provide it?",
                allow_interruptions=True
            )
        return
    
    try:
        # Parse the stored DOB to format it nicely for confirmation
        dob_date = parser.parse(dob)
        formatted_dob = dob_date.strftime("%B %d, %Y")  # e.g., "January 15, 1980"
        
        # Check if caller is calling for self or someone else
        calling_for_self = getattr(userdata, "customer_calling_for_self", True)
        
        # Ask for confirmation with appropriate pronouns
        if calling_for_self:
            confirmation_msg = f"Just to confirm, your date of birth is {formatted_dob}. Is that correct?"
        else:
            confirmation_msg = f"Just to confirm, their date of birth is {formatted_dob}. Is that correct?"
            
        await context.session.say(confirmation_msg, allow_interruptions=True)
        
        logger.info(f"SaveDOBCollector: Asking for confirmation of DOB: {formatted_dob}")
        
    except Exception as e:
        logger.error(f"SaveDOBCollector: Error formatting DOB for confirmation: {e}")
        # Fallback to simple format
        calling_for_self = getattr(userdata, "customer_calling_for_self", True)
        
        if calling_for_self:
            fallback_msg = f"Just to confirm, your date of birth is {dob}. Is that correct?"
        else:
            fallback_msg = f"Just to confirm, their date of birth is {dob}. Is that correct?"
            
        await context.session.say(fallback_msg, allow_interruptions=True)

@function_tool()
async def on_save_dob_confirmed(
    context: RunContext_T,
) -> Agent:
    """
    Called when DOB has been successfully collected and confirmed.
    Routes to GenderCollector.
    
    Returns:
        The next agent to transfer to
    """
    userdata = context.userdata
    userdata.save_dob_provided = True
    
    logger.info(f"SaveDOBCollector: DOB confirmed - {userdata.customer_dob}, proceeding to GenderCollector")
    
    # Route to GenderCollector
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("gendercollector")

@function_tool()
async def on_save_dob_not_confirmed(
    context: RunContext_T,
) -> Agent:
    """
    Called when customer doesn't confirm the DOB they provided.
    Clear the DOB and proceed to next stage anyway.
    
    Returns:
        The next agent to transfer to
    """
    userdata = context.userdata
    
    # Clear the DOB since it wasn't confirmed
    userdata.customer_dob = None
    userdata.customer_age = None
    userdata.save_dob_provided = False
    userdata.dob_collection_failed = True
    
    logger.info("SaveDOBCollector: DOB not confirmed, clearing DOB and proceeding to GenderCollector")
    
    # Still route to GenderCollector
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("gendercollector")

@function_tool()
async def on_save_dob_not_provided(
    context: RunContext_T,
) -> Agent:
    """
    Called when customer refuses to provide DOB or doesn't confirm it.
    Mark as not provided and immediately proceed to next stage.
    
    IMPORTANT: This should be called immediately after saying "Thank you."
    Do not wait for any additional user input.
    
    Returns:
        The next agent to transfer to
    """
    userdata = context.userdata
    userdata.save_dob_provided = False
    userdata.dob_collection_failed = True
    
    logger.info("SaveDOBCollector: DOB not provided/refused, proceeding to GenderCollector")
    
    # Immediately route to GenderCollector - no waiting
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("gendercollector")

@function_tool()
async def handle_presence_acknowledgment(context: RunContext_T):
    """Called when user responds to 'Are you still there?' - repeats the last DOB question."""
    userdata = context.userdata
    
    # Clear the silence check flag
    if hasattr(userdata, 'silence_check_asked'):
        userdata.silence_check_asked = False
        logger.info("SaveDOBCollector: Clearing silence_check_asked flag and repeating last question")
    
    # Check if we have a DOB to confirm
    dob = getattr(userdata, 'customer_date_of_birth', None)
    if dob:
        # We have a DOB stored, so we were waiting for confirmation
        await validate_save_dob(context)
    else:
        # No DOB yet, repeat the initial request
        caller_for_self = getattr(userdata, "customer_calling_for_self", True)
        if caller_for_self:
            from ..save_dob_collector.prompts import DOB_REQUEST_MESSAGE_SELF
            await context.session.say(DOB_REQUEST_MESSAGE_SELF, allow_interruptions=True)
        else:
            from ..save_dob_collector.prompts import DOB_REQUEST_MESSAGE_OTHER
            await context.session.say(DOB_REQUEST_MESSAGE_OTHER, allow_interruptions=True)
    
    return None

@function_tool()
async def proceed_to_next_stage(
    context: RunContext_T,
) -> Agent:
    """
    Proceed to the next stage regardless of DOB collection status.
    
    Returns:
        The next agent to transfer to
    """
    userdata = context.userdata
    
    # Check if DOB was provided
    if hasattr(userdata, 'customer_dob') and userdata.customer_dob:
        logger.info(f"SaveDOBCollector: Proceeding with DOB: {userdata.customer_dob}")
    else:
        logger.info("SaveDOBCollector: Proceeding without DOB")
        userdata.dob_collection_failed = True
    
    # Route to GenderCollector
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("gendercollector")