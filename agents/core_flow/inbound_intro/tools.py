import logging
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from agents.shared.user_data import UserData
from .prompts import EXISTING_CUSTOMER_MESSAGE

logger = logging.getLogger("inboundintro")
RunContext_T = RunContext[UserData]


# ---------------------------------------------------------
# TOOL 1 – Caller is calling for themselves
# ---------------------------------------------------------
@function_tool()
async def caller_is_self(
    response: Annotated[str, Field(description="The caller's complete response when asked about beneficiary. Pass the ENTIRE user message.")],
    context: RunContext_T
):
    """
    Process when caller indicates they are calling for themselves.
    
    CRITICAL: Always call this function when the user provides a response that suggests "self".
    This function will validate the response and track retry attempts.
    
    Valid responses: "for me", "myself", "for myself", "me", "it's for me", "yes" (in context)
    Invalid responses: unclear, silence, unrelated answers
    """
    logger.info("TOOL CALLED: caller_is_self")
    userdata = context.userdata
    
    # Initialize retry counter if it doesn't exist
    if not hasattr(userdata, 'beneficiary_retry_count'):
        userdata.beneficiary_retry_count = 0
    
    user_input = response.strip().lower()
    logger.info(f"Beneficiary response (self): '{user_input}'")
    
    # Valid "self" responses
    valid_self_responses = [
        "me", "myself", "for me", "for myself", "it's for me", 
        "its for me", "i am", "self", "yes me", "that's me"
    ]
    
    # Check if response is valid
    is_valid = any(phrase in user_input for phrase in valid_self_responses)
    
    if not is_valid and len(user_input) < 2:
        # Response too short or unclear
        userdata.beneficiary_retry_count += 1
        logger.warning(f"Beneficiary: Invalid/unclear response. Retry count: {userdata.beneficiary_retry_count}")
        
        if userdata.beneficiary_retry_count >= 2:
            logger.info("Beneficiary attempt limit reached → defaulting to 'self'")
            # Default to self after 2 attempts
            userdata.customer_calling_for_self = True
            userdata.beneficiary_retry_count = 0
            
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent("contactnamecollector")
        
        # Retry with clearer question
        if userdata.beneficiary_retry_count == 1:
            return "I didn't catch that. Are you calling about insurance for yourself, or for someone else?"
        else:
            return "Please say 'for myself' or 'for someone else'."
    
    # Valid response - proceed
    logger.info("Caller confirmed: calling for self")
    userdata.customer_calling_for_self = True
    userdata.beneficiary_retry_count = 0

    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("contactnamecollector")


# ---------------------------------------------------------
# TOOL 5 – Caller is calling for someone else
# ---------------------------------------------------------
@function_tool()
async def caller_is_other(
    response: Annotated[str, Field(description="The caller's complete response when asked about beneficiary. Pass the ENTIRE user message.")],
    context: RunContext_T
):
    """
    Process when caller indicates they are calling for someone else.
    
    CRITICAL: Always call this function when the user provides a response that suggests "other".
    This function will validate the response and track retry attempts.
    
    Valid responses: "someone else", "for someone", "for my mom", "for my dad", "other", "not me"
    Invalid responses: unclear, silence, unrelated answers
    """
    logger.info("TOOL CALLED: caller_is_other")
    userdata = context.userdata
    
    # Initialize retry counter if it doesn't exist
    if not hasattr(userdata, 'beneficiary_retry_count'):
        userdata.beneficiary_retry_count = 0
    
    user_input = response.strip().lower()
    logger.info(f"Beneficiary response (other): '{user_input}'")
    
    # Valid "other" responses
    valid_other_responses = [
        "someone else", "for someone", "other", "another person",
        "my mom", "my dad", "my mother", "my father", "my spouse",
        "my wife", "my husband", "my parent", "not me", "not for me"
    ]
    
    # Check if response is valid
    is_valid = any(phrase in user_input for phrase in valid_other_responses)
    
    if not is_valid and len(user_input) < 2:
        # Response too short or unclear
        userdata.beneficiary_retry_count += 1
        logger.warning(f"Beneficiary: Invalid/unclear response. Retry count: {userdata.beneficiary_retry_count}")
        
        if userdata.beneficiary_retry_count >= 2:
            logger.info("Beneficiary attempt limit reached → defaulting to 'self'")
            # Default to self after 2 attempts
            userdata.customer_calling_for_self = True
            userdata.beneficiary_retry_count = 0
            
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent("contactnamecollector")
        
        # Retry with clearer question
        if userdata.beneficiary_retry_count == 1:
            return "I didn't catch that. Are you calling about insurance for yourself, or for someone else?"
        else:
            return "Please say 'for myself' or 'for someone else'."
    
    # Valid response - proceed
    logger.info("Caller confirmed: calling for someone else")
    userdata.customer_calling_for_self = False
    userdata.beneficiary_retry_count = 0

    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("contactnamecollector")


# ---------------------------------------------------------
# NEW TOOL – Beneficiary response unclear/invalid
# ---------------------------------------------------------
@function_tool()
async def beneficiary_response_unclear(context: RunContext_T):
    """
    Called when the beneficiary response is completely unclear or invalid.
    Tracks retry attempts and defaults to "self" after 2 attempts.
    
    Use this when:
    - Caller gives an unrelated answer
    - Caller says something that doesn't indicate self or other
    - Caller's response is ambiguous
    """
    logger.info("TOOL CALLED: beneficiary_response_unclear")
    userdata = context.userdata
    
    # Initialize retry counter if it doesn't exist
    if not hasattr(userdata, 'beneficiary_retry_count'):
        userdata.beneficiary_retry_count = 0
    
    userdata.beneficiary_retry_count += 1
    logger.warning(f"Beneficiary: Unclear response. Retry count: {userdata.beneficiary_retry_count}")
    
    if userdata.beneficiary_retry_count >= 2:
        logger.info("Beneficiary attempt limit reached → defaulting to 'self'")
        # Default to self after 2 attempts
        userdata.customer_calling_for_self = True
        userdata.beneficiary_retry_count = 0
        
        await context.session.say(
            "I'll proceed assuming you're calling for yourself.",
            allow_interruptions=False
        )
        
        from agents.registry import AgentRegistry
        return AgentRegistry.get_agent("contactnamecollector")
    
    # First retry - ask more clearly
    await context.session.say(
        "I didn't catch that. Are you calling about insurance for yourself, or for someone else?",
        allow_interruptions=True
    )
    
    return None


