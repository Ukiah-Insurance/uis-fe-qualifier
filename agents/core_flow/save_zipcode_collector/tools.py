import logging
import re
import pandas as pd
import pgeocode
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from livekit.agents import get_job_context
from livekit import api
from agents.shared.user_data import UserData
from agents.registry import AgentRegistry

logger = logging.getLogger("mutual-qualifier")

RunContext_T = RunContext[UserData]

# State code to full name mapping
STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "PR": "Puerto Rico", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VI": "Virgin Islands", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "DC": "District of Columbia"
}


# ---------------------------------------------------------------------
# ZIP UPDATE → COMPLETE IMPLEMENTATION
# ---------------------------------------------------------------------
@function_tool()
async def save_update_zip(
    zip: Annotated[str, Field(description="Extract digits from user input. IMPORTANT: Convert letter 'O' (oh) to digit '0' (zero) before extracting, as STT often transcribes 'zero' as 'O'. Pass 'NONE' if no digits present.")],
    context: RunContext_T
) -> str:
    """Called EVERY TIME the user provides a response. Pass digits only, or 'NONE' if no digits."""
    user_message = zip.strip()
    userdata = context.session.userdata
    
    logger.info(f"SaveZipCodeCollector: Processing ZIP input: '{user_message}'")
    
    # CASE 1: Check for "NONE" (no digits in user response)
    if user_message.upper() == "NONE":
        logger.warning("No digits in final ZIP attempt")
        userdata.customer_zip = None
        userdata.customer_state = None
        userdata.customer_state_valid = False
        
        await context.session.say(
            "I'm unable to get a valid ZIP code. Let's continue without it.",
            allow_interruptions=False
        )
        return AgentRegistry.get_agent("phonenumbercollector")
    
    # CASE 2: Extract digits (LLM should have already done this, but ensure clean digits)
    digits_only = re.sub(r'[^0-9]', '', user_message)
    
    # CASE 3: Check for exactly 5 digits
    if len(digits_only) != 5:
        logger.warning(f"Invalid ZIP length in final attempt: {len(digits_only)} digits")
        
        # Set flags to indicate invalid ZIP
        userdata.customer_zip = None
        userdata.customer_state = None  
        userdata.customer_state_valid = False
        
        # Provide specific feedback for final attempt
        if len(digits_only) == 0:
            # This shouldn't happen if LLM passed "NONE" correctly, but handle it
            await context.session.say(
                "I'm unable to get a valid ZIP code. Let's continue without it.",
                allow_interruptions=False
            )
        elif len(digits_only) < 5:
            await context.session.say(
                f"I need exactly 5 digits for a ZIP code, but I only got {len(digits_only)}. Let's continue without it.",
                allow_interruptions=False
            )
        else:
            await context.session.say(
                "I need exactly 5 digits for a ZIP code. Let's continue without it.",
                allow_interruptions=False
            )
        
        logger.info("Invalid ZIP in SaveZipCodeCollector - moving to phone number collector")
        return AgentRegistry.get_agent("phonenumbercollector")
    
    zip_code = digits_only
    logger.info(f"SaveZipCodeCollector: Extracted ZIP: {zip_code}")

    # Check for Puerto Rico and Virgin Islands ZIP ranges FIRST
    # pgeocode doesn't include territory data, so we handle these separately
    zip_int = int(zip_code)

    if (600 <= zip_int <= 799) or (900 <= zip_int <= 999):
        # Puerto Rico ZIP code
        userdata.customer_zip = zip_code
        userdata.customer_state = "PR"
        userdata.customer_state_valid = False  # PR is out of footprint
        logger.info(f"Valid Puerto Rico ZIP: {zip_code}")
    elif 800 <= zip_int <= 899:
        # Virgin Islands ZIP code
        userdata.customer_zip = zip_code
        userdata.customer_state = "VI"
        userdata.customer_state_valid = False  # VI is out of footprint
        logger.info(f"Valid Virgin Islands ZIP: {zip_code}")
    else:
        # Regular US ZIP - validate with pgeocode
        nomi = pgeocode.Nominatim('us')
        location = nomi.query_postal_code(zip_code)

        # Check if ZIP has valid state
        if pd.isna(location.state_code):
            logger.warning(f"Invalid ZIP {zip_code} - no state found")

            # Set flags to indicate invalid ZIP
            userdata.customer_zip = None
            userdata.customer_state = None
            userdata.customer_state_valid = False

            # No retry counting - just move forward
            logger.info("Invalid ZIP in SaveZipCodeCollector - moving to phone number collector")
            await context.session.say(
                "I'm unable to validate that ZIP code. Let's continue.",
                allow_interruptions=False
            )
            return AgentRegistry.get_agent("phonenumbercollector")

        # Valid US ZIP - store it
        userdata.customer_zip = zip_code
        userdata.customer_state = str(location.state_code).upper()

        # Check if state is serviceable
        userdata.customer_state_valid = userdata.customer_state not in ["NY", "ME", "PR", "VI"]
        logger.info(f"Valid US ZIP: {zip_code}, State: {userdata.customer_state}")
    
    logger.info(f"Valid ZIP: {zip_code}, State: {userdata.customer_state}, Valid: {userdata.customer_state_valid}")
    
    # Check if this is a mid-call update
    if getattr(userdata, "customer_update_zipcode", False):
        logger.info("ZipCollector: Mid-call ZIP update detected")
        userdata.zip_confirmed = True  # Mark as confirmed since we're updating
    
    return f"ZIP code {zip_code} captured successfully."

# Keep the original update_zip function for backward compatibility
@function_tool()
async def update_zip(
    zip: Annotated[str, Field(description="The customer's zip code - pass ANY digits they mention, regardless of format or validity")],
    context: RunContext_T
) -> str:
    """Backward compatibility wrapper that calls save_update_zip."""
    return await save_update_zip(zip, context)

# ---------------------------------------------------------------------
# ZIP VALIDATION + STATE HANDLING
# ---------------------------------------------------------------------
@function_tool()
async def validate_zipcode(context: RunContext_T) -> None:
    """Validate and confirm ZIP code and the state. Returns None to keep agent active for confirmation."""
    userdata = context.session.userdata
    
    # Get the most recently stored ZIP
    zip_code = getattr(userdata, "customer_zip", None)
    
    if not zip_code:
        logger.error("validate_zipcode called but no ZIP code found")
        await context.session.say(
            "I don't have your ZIP code yet. Could you please provide it?",
            allow_interruptions=True
        )
        return None

    # Get state
    customer_state = getattr(userdata, "customer_state", "unknown")
    caller_for_self = getattr(userdata, "customer_calling_for_self", None)

    logger.info(f"Validating ZIP: {zip_code}, State: {customer_state}")
    
    # Get full state name for confirmation
    state_full_name = STATE_NAMES.get(customer_state, customer_state)

    # Only use customer name when calling for self (otherwise the name is of the person to be insured, not the caller)
    if caller_for_self is True:
        customer_name = getattr(userdata, "customer_first_name", None) or "there"
        confirmation_msg = f"Thank you {customer_name}. Just to confirm, that was {zip_code}. That's in the state of {state_full_name}."
    else:
        confirmation_msg = f"Thank you. Just to confirm, that was {zip_code}. That's in the state of {state_full_name}."

    # Speak confirmation
    await context.session.say(confirmation_msg, allow_interruptions=False)
    
    await context.session.say(
        "correct?",
        allow_interruptions=True
    )

    # CRITICAL: Return None to keep the agent active
    # The LLM will now listen for the user's yes/no response
    # and call the appropriate next function based on their answer
    return None


# ---------------------------------------------------------------------
# AFTER ZIP CONFIRMED → ROUTING + OOF HANDLING
# ---------------------------------------------------------------------
@function_tool()
async def on_zipcode_provided_and_state_determined(context: RunContext_T):
    """
    After ZIP and state have been confirmed, determine whether:
    - state is valid
    - state is OOF (out of footprint)
    - continue to CA privacy notice flow
    - continue to phone number collection OR return to previous agent if mid-flow update
    """
    userdata = context.session.userdata
    
    # Mark as confirmed
    userdata.zip_confirmed = True
    
    customer_state = userdata.customer_state
    state_valid = getattr(userdata, "customer_state_valid", True)
    
    logger.info(f"ZIP confirmed - State: {customer_state}, Valid: {state_valid}")

    # -----------------------------
    # Case 1: ZIP invalid for carrier
    # -----------------------------
    if userdata.customer_state in ["NY", "ME", "PR", "VI"]:
        logger.info(f"OOF State: {userdata.customer_state} - ending call")
        userdata.call_ending_reason = f"OOF State: {userdata.customer_state}"
        userdata.customer_state_valid = False
    # Check for non-serviceable states
    if not userdata.customer_state_valid:
        logger.info(f"Non-serviceable state: {userdata.customer_state}")
        userdata.customer_state_valid = False
    
    # -----------------------------
    # Case 3: California → Extra privacy notice
    # -----------------------------
    if customer_state == "CA":
        logger.info("CA state - delivering privacy notice")
        await context.session.say(
            "Colonial Penn collects information from you to offer services products and information that we think "
            "will be of interest to you. To learn more about the information we collect, how we use it and your rights, "
            "including the right to opt out of the sale of personal information, please visit our company's website "
            "where our privacy notice can be found.",
            allow_interruptions=False
        )

    # ------------------------------------------
    # CHECK IF THIS IS A MID-FLOW ZIP UPDATE
    # ------------------------------------------
    # FIXED: Check for customer_update_zipcode instead of zip_update_flow
    if getattr(userdata, "customer_update_zipcode", False):
            logger.info("ZIP updated mid-flow – routing back to previous agent")
            
            # Clear the flag
            userdata.customer_update_zipcode = False
            
            if userdata.prev_agent:
                prev_agent_name = userdata.prev_agent.__class__.__name__.lower()
                userdata.prev_agent = None
                
                logger.info(f"Routing back to previous agent: {prev_agent_name}")
                
                from agents.registry import AgentRegistry
                agent = AgentRegistry.get_agent(prev_agent_name)
                
                if agent:
                    logger.info(f"✅ Successfully retrieved agent: {agent.__class__.__name__}")
                    return agent
                else:
                    logger.error(f"❌ Failed to retrieve agent for: {prev_agent_name}")
            
            # If no previous agent stored → default next step
            logger.info("No previous agent stored – sending to phone number collector")
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent("phonenumbercollector")

    # -----------------------------
    # Case 4: Normal flow → move forward to phone number collection
    # -----------------------------
    logger.info(f"Proceeding to phone number collection for state: {customer_state}")
    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("phonenumbercollector")

# ---------------------------------------------------------------------
# ZIP CORRECTION - When user says NO to confirmation
# ---------------------------------------------------------------------
@function_tool()
async def on_zipcode_confirmed(context: RunContext_T):
    """
    Triggered when the user says YES to the confirmation.
    Routes to on_zipcode_provided_and_state_determined which handles both update and normal flows.
    """
    userdata = context.session.userdata
    logger.info("ZIP code confirmed by user")

    if not userdata.customer_zip:
        logger.warning("ZIP confirmation attempted but ZIP missing")
        await context.session.say(
            "I don't have your ZIP code yet. Could you please provide it?",
            allow_interruptions=True
        )
        return None

    # Mark as confirmed
    userdata.zip_confirmed = True
    
    # Route through the main logic that handles OOF, CA privacy, and update flows
    return await on_zipcode_provided_and_state_determined(context)


    # Regular flow: Proceed with ZIP and state validation
    # return await on_zipcode_provided_and_state_determined(context)


@function_tool()
async def on_zipcode_incorrect(context: RunContext_T) -> None:
    """Called when user says the ZIP code or state is incorrect."""
    logger.info("User indicated ZIP/state is incorrect - requesting new ZIP")

    from .prompts import ZIPCODE_INCORRECT_MESSAGE, ZIPCODE_INCORRECT_OTHER_MESSAGE

    userdata = context.session.userdata
    caller_for_self = getattr(userdata, "customer_calling_for_self", None)

    if caller_for_self is False:
        prompt = ZIPCODE_INCORRECT_OTHER_MESSAGE
    else:
        prompt = ZIPCODE_INCORRECT_MESSAGE

    await context.session.say(prompt, allow_interruptions=True)

    # Stay in current agent to collect new ZIP
    return None
# ---------------------------------------------------------------------
# ZIP NOT GIVEN
# ---------------------------------------------------------------------
@function_tool()
async def on_zipcode_not_given(context: RunContext_T):
    """Caller did not provide ZIP → move forward without ZIP."""
    logger.info("ZIP not provided - moving forward to phone number collector")
    userdata = context.userdata
    
    # Mark that ZIP was not collected
    userdata.customer_zip = None
    userdata.customer_state = None
    userdata.customer_state_valid = False
    
    await context.session.say(
        "No problem, let's continue.",
        allow_interruptions=False
    )
    
    return AgentRegistry.get_agent("phonenumbercollector")

