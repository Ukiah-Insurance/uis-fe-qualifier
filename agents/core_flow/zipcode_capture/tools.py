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

@function_tool()
async def update_zip(
    numbers: Annotated[str, Field(description="Extract digits from user input. IMPORTANT: Convert letter 'O' (oh) to digit '0' (zero) before extracting, as STT often transcribes 'zero' as 'O'. Pass 'NONE' if no digits present.")],
    context: RunContext_T
) -> str:
    """MANDATORY: Call when user provides ANY response. Pass digits only, or 'NONE' if no digits."""
    userdata = context.session.userdata
    user_input = numbers.strip()
    
    logger.info(f"Processing ZIP input: '{user_input}'")
    
    # CASE 1: Check for "NONE" (no digits in user response)
    if user_input.upper() == "NONE":
        logger.warning("No digits provided by user")
        userdata.customer_zip = None
        userdata.customer_state_valid = False
        
        await context.session.say(
            "I didn't hear any numbers.",
            allow_interruptions=True
        )
        return AgentRegistry.get_agent("savezipcodecollector")
    
    # CASE 2: Extract digits from the input (LLM should have already done this, but ensure clean digits)
    digits_only = re.sub(r'[^0-9]', '', user_input)
    
    # CASE 3: Check for exactly 5 digits
    if len(digits_only) != 5:
        logger.warning(f"Invalid ZIP length: {len(digits_only)} digits in '{user_input}'")
        userdata.customer_zip = None
        userdata.customer_state_valid = False
        
        # Provide specific feedback based on length
        if len(digits_only) == 0:
            # This shouldn't happen if LLM passed "NONE" correctly, but handle it
            await context.session.say(
                "I didn't hear any numbers.",
                allow_interruptions=True
            )
        elif len(digits_only) < 5:
            await context.session.say(
                f"I only heard {len(digits_only)} digit{'s' if len(digits_only) > 1 else ''}.",
                allow_interruptions=True
            )
        else:
            await context.session.say(
                "That's too many digits.",
                allow_interruptions=True
            )
        
        # Always move forward to SaveZipCodeCollector - no retry counting
        logger.info("Invalid ZIP - routing to SaveZipCodeCollector")
        return AgentRegistry.get_agent("savezipcodecollector")
    
    zip_code = digits_only
    logger.info(f"Extracted ZIP candidate: {zip_code}")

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
            # Invalid ZIP - route to SaveZipCodeCollector
            logger.warning(f"Invalid ZIP {zip_code} - no state found")

            # Set flag to indicate invalid ZIP
            userdata.customer_zip = None
            userdata.customer_state_valid = False

            # Always move forward to SaveZipCodeCollector - no retry counting
            logger.info("Invalid ZIP - routing to SaveZipCodeCollector")
            return AgentRegistry.get_agent("savezipcodecollector")

        # Valid US ZIP - store it
        userdata.customer_zip = zip_code
        userdata.customer_state = str(location.state_code).upper()

        # Check if state is serviceable
        userdata.customer_state_valid = userdata.customer_state not in ["NY", "ME", "PR", "VI"]
        logger.info(f"Valid US ZIP: {zip_code}, State: {userdata.customer_state}")
    
    # Get full state name for confirmation
    state_full_name = STATE_NAMES.get(userdata.customer_state, userdata.customer_state)
    
    # Confirm with user
    customer_name = getattr(userdata, "customer_first_name", "there")
    await context.session.say(
        f"Thank you . Just to confirm, that was {zip_code}. That's in the state of {state_full_name}. Is that correct?",
        allow_interruptions=True
    )
    return None

@function_tool()
async def confirm_zip(context: RunContext_T):
    """Call when user confirms the ZIP code is correct (yes/correct/right/etc)"""
    userdata = context.session.userdata
    logger.info("ZIP confirmed by user")
    
    userdata.zip_confirmed = True
    
    # Check for OOF states
    if userdata.customer_state in ["NY", "ME", "PR", "VI"]:
        logger.info(f"OOF State: {userdata.customer_state} - ending call")
        userdata.call_ending_reason = f"OOF State: {userdata.customer_state}"
        userdata.customer_state_valid = False
    # Check for non-serviceable states
    if not userdata.customer_state_valid:
        logger.info(f"Non-serviceable state: {userdata.customer_state}")
        userdata.customer_state_valid = False
    
    # California privacy notice
    if userdata.customer_state == "CA":
        logger.info("CA privacy notice")
        await context.session.say(
            "Colonial Penn collects information from you to offer services products and information that we think "
            "will be of interest to you. To learn more about the information we collect, how we use it and your rights, "
            "including the right to opt out of the sale of personal information, please visit our company's website "
            "where our privacy notice can be found.",
            allow_interruptions=False
        )
    
    # Move to phone number collection
    logger.info("Moving to phone number collection")
    return AgentRegistry.get_agent("phonenumbercollector")

@function_tool()
async def deny_zip(context: RunContext_T):
    """Call when user says the ZIP code is wrong/incorrect/no"""
    userdata = context.session.userdata
    logger.info("User denied ZIP - routing to SaveZipCodeCollector")
    
    # Clear the ZIP since user said it's wrong
    userdata.customer_zip = None
    userdata.customer_state = None
    userdata.customer_state_valid = False
    
    # Always move forward to SaveZipCodeCollector - no retry counting
    logger.info("ZIP denied - routing to SaveZipCodeCollector for retry")
    return AgentRegistry.get_agent("savezipcodecollector")
