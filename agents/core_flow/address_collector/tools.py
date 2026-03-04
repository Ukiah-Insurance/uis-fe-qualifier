import logging
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from agents.shared.user_data import UserData
from agents.registry import AgentRegistry

logger = logging.getLogger("addresscollector")
RunContext_T = RunContext[UserData]

# US State abbreviation mapping
STATE_ABBREVIATIONS = {
    # Full state names to abbreviations
    'alabama': 'AL', 'alaska': 'AK', 'arizona': 'AZ', 'arkansas': 'AR',
    'california': 'CA', 'colorado': 'CO', 'connecticut': 'CT', 'delaware': 'DE',
    'florida': 'FL', 'georgia': 'GA', 'hawaii': 'HI', 'idaho': 'ID',
    'illinois': 'IL', 'indiana': 'IN', 'iowa': 'IA', 'kansas': 'KS',
    'kentucky': 'KY', 'louisiana': 'LA', 'maine': 'ME', 'maryland': 'MD',
    'massachusetts': 'MA', 'michigan': 'MI', 'minnesota': 'MN', 'mississippi': 'MS',
    'missouri': 'MO', 'montana': 'MT', 'nebraska': 'NE', 'nevada': 'NV',
    'new hampshire': 'NH', 'new jersey': 'NJ', 'new mexico': 'NM', 'new york': 'NY',
    'north carolina': 'NC', 'north dakota': 'ND', 'ohio': 'OH', 'oklahoma': 'OK',
    'oregon': 'OR', 'pennsylvania': 'PA', 'rhode island': 'RI', 'south carolina': 'SC',
    'south dakota': 'SD', 'tennessee': 'TN', 'texas': 'TX', 'utah': 'UT',
    'vermont': 'VT', 'virginia': 'VA', 'washington': 'WA', 'west virginia': 'WV',
    'wisconsin': 'WI', 'wyoming': 'WY',
    # Territories and DC
    'district of columbia': 'DC', 'washington dc': 'DC', 'washington d.c.': 'DC',
    'puerto rico': 'PR', 'guam': 'GU', 'virgin islands': 'VI',
    'american samoa': 'AS', 'northern mariana islands': 'MP'
}

# Valid 2-letter state abbreviations set
VALID_STATE_ABBR = {
    'AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DE', 'FL', 'GA',
    'HI', 'ID', 'IL', 'IN', 'IA', 'KS', 'KY', 'LA', 'ME', 'MD',
    'MA', 'MI', 'MN', 'MS', 'MO', 'MT', 'NE', 'NV', 'NH', 'NJ',
    'NM', 'NY', 'NC', 'ND', 'OH', 'OK', 'OR', 'PA', 'RI', 'SC',
    'SD', 'TN', 'TX', 'UT', 'VT', 'VA', 'WA', 'WV', 'WI', 'WY',
    'DC', 'PR', 'GU', 'VI', 'AS', 'MP'
}

def normalize_state_to_abbreviation(state_input: str) -> str | None:
    """
    Convert a state name or abbreviation to a valid 2-letter abbreviation.
    
    Args:
        state_input: State name or abbreviation
        
    Returns:
        Valid 2-letter state abbreviation in uppercase, or None if invalid
    """
    if not state_input:
        return None
    
    # Clean and normalize input
    state_clean = state_input.strip().upper()
    
    # Check if it's already a valid 2-letter abbreviation
    if len(state_clean) == 2 and state_clean in VALID_STATE_ABBR:
        return state_clean
    
    # Try to match full state name
    state_lower = state_input.strip().lower()
    
    # Direct lookup
    if state_lower in STATE_ABBREVIATIONS:
        return STATE_ABBREVIATIONS[state_lower]
    
    # Handle common variations
    # Remove "state of" prefix if present
    if state_lower.startswith('state of '):
        state_lower = state_lower[9:]
        if state_lower in STATE_ABBREVIATIONS:
            return STATE_ABBREVIATIONS[state_lower]
    
    # Try without periods for D.C.
    state_no_periods = state_lower.replace('.', '')
    if state_no_periods in STATE_ABBREVIATIONS:
        return STATE_ABBREVIATIONS[state_no_periods]
    
    # Check common misspellings and variations
    # Handle "Mass" for Massachusetts, "Penn" for Pennsylvania, etc.
    common_shortcuts = {
        'mass': 'MA', 'penn': 'PA', 'conn': 'CT', 'mich': 'MI',
        'wash': 'WA', 'cali': 'CA', 'jersey': 'NJ', 'york': 'NY'
    }
    
    for shortcut, abbr in common_shortcuts.items():
        if state_lower.startswith(shortcut):
            return abbr
    
    # If nothing matches, return None
    855-402-4849
    
    return None

@function_tool()
async def update_address(
    address: Annotated[str, Field(description="Street address and city")],
    context: RunContext_T
):
    logger.info("AddressCollector: update_address called")
    userdata = context.userdata
    raw = address.strip()
    userdata.customer_address_raw = raw

    street = city = state = None
    parts = [p.strip() for p in raw.split(",") if p.strip()]

    if len(parts) >= 3:
        street = parts[0]
        city = parts[-2]
        state = parts[-1]
    elif len(parts) == 2:
        street = parts[0]
        # try to parse last token as state abbreviation if uppercase 2 letters
        last = parts[1].split()
        if len(last) >= 2 and len(last[-1]) == 2:
            city = " ".join(last[:-1])
            state = last[-1]
        else:
            city = parts[1]
    else:
        # Single part - assume it's the street address
        street = raw

    # FIX 1: Use correct field names to match JSON output
    if street:
        userdata.customer_street_address = street  # Changed from customer_street
        
    if city:
        userdata.customer_city = city
    
    # FIX 2: CRITICAL - Only update state if we successfully parsed one AND it's valid
    # Convert to 2-letter abbreviation and validate before storing
    if state:
        validated_state = normalize_state_to_abbreviation(state)
        if validated_state:
            userdata.customer_state = validated_state
            logger.info(f"State '{state}' normalized to '{validated_state}'")
        else:
            logger.warning(f"Invalid state '{state}' - preserving existing: {getattr(userdata, 'customer_state', None)}")
    else:
        logger.info(f"No state parsed from address, preserving existing state: {getattr(userdata, 'customer_state', None)}")
    
    logger.info(f"AddressCollector: stored street={street}, city={city}, state={getattr(userdata, 'customer_state', None) or 'preserved'}")
    return "Address stored."

@function_tool()
async def validate_address(context: RunContext_T):
    logger.info("AddressCollector: validate_address called")
    userdata = context.session.userdata
    
    # FIX 3: Use correct field names
    street = (
        getattr(userdata, "customer_street_address", None) or 
        getattr(userdata, "customer_address_raw", None)
    )
    city = getattr(userdata, "customer_city", None)
    state = getattr(userdata, "customer_state", None)

    if not street:
        return None

    if street and city and state:
        await context.session.say(
            f"To confirm, the address is {street}, and in {city}, {state}, correct?",
            allow_interruptions=False
        )
    elif street and city:
        await context.session.say(
            f"To confirm, the address is {street}, and in {city}, correct?",
            allow_interruptions=False
        )
    else:
        await context.session.say(
            f"To confirm, the address is {street}, correct?",
            allow_interruptions=False
        )

@function_tool()
async def on_address_confirmed(context: RunContext_T):
    """Called when user confirms the address is correct.
    
    This handles two scenarios:
    1. Regular flow: Proceed to next stage after address validation
    2. Update flow: Return to previous agent if address was being corrected mid-call
    """
    userdata = context.userdata
    userdata.address_confirmed = True
    
    # FIX 4: Log correct field names
    logger.info(f"Address confirmed: street={getattr(userdata, 'customer_street_address', None)}, city={userdata.customer_city}")

    # Check if this was an update/correction flow (mid-call address change)
    if userdata.customer_update_address:
        logger.info("Address update flow detected - returning to previous agent")
        userdata.customer_update_address = None
        
        # Return to the agent that initiated the address update
        if userdata.prev_agent:
            class_name = userdata.prev_agent.__class__.__name__.lower()
            userdata.prev_agent = None
            
            # Import BaseAgent to access _transfer_to_agent method
            from agents.shared.base_agent import BaseAgent
            base_agent = BaseAgent()
            return await base_agent._transfer_to_agent(class_name, context)
        
        # Fallback if prev_agent not set
        logger.warning("No prev_agent found in update flow, proceeding to email collector")
        return AgentRegistry.get_agent("emailcollector")

    # Regular flow: Proceed to email collection
    logger.info("Regular flow - proceeding to email collector")
    return AgentRegistry.get_agent("emailcollector")

@function_tool()
async def on_address_not_confirmed(context: RunContext_T):
    """
    Called when customer doesn't confirm the address after being asked.
    Routes to SaveAddressCollector for second attempt.
    """
    userdata = context.userdata
    
    # Clear the address since it wasn't confirmed
    userdata.customer_street_address = None
    userdata.customer_city = None
    # Note: We DON'T clear customer_state here because it may have been set from zip code
    userdata.address_confirmed = False
    
    logger.info("AddressCollector: Address not confirmed, routing to SaveAddressCollector for second attempt")
    return AgentRegistry.get_agent("saveaddresscollector")

@function_tool()
async def on_address_not_given(context: RunContext_T):
    """
    Called when customer refuses to provide address initially.
    Routes to SaveAddressCollector for second attempt.
    """
    userdata = context.userdata
    userdata.customer_street_address = None
    userdata.customer_city = None
    # Note: We DON'T clear customer_state here because it may have been set from zip code
    
    logger.info("AddressCollector: Address not provided, routing to SaveAddressCollector for second attempt")
    return AgentRegistry.get_agent("saveaddresscollector")

