import logging
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext, Agent
from agents.shared.user_data import UserData
from agents.registry import AgentRegistry
# Import state validation from address_collector
from agents.core_flow.address_collector.tools import normalize_state_to_abbreviation

logger = logging.getLogger("saveaddresscollector")
RunContext_T = RunContext[UserData]

@function_tool()
async def update_save_address(
    address: Annotated[str, Field(description="Street address and city")],
    context: RunContext_T
) -> str:
    """
    Update and parse the customer's address in userdata.
    
    Args:
        context: The current run context
        address: The address string provided by the customer
    
    Returns:
        Confirmation message
    """
    logger.info("SaveAddressCollector: update_save_address called")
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

    # Use correct field names to match JSON output
    if street:
        userdata.customer_street_address = street
        
    if city:
        userdata.customer_city = city
    
    # Only update state if we successfully parsed one AND it's valid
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
    
    logger.info(f"SaveAddressCollector: stored street={street}, city={city}, state={getattr(userdata, 'customer_state', None) or 'preserved'}")
    return "Address stored."

@function_tool()
async def validate_save_address(context: RunContext_T) -> None:
    """
    Ask for confirmation of the stored address.
    This should be called after update_save_address.
    
    Args:
        context: The current run context
    """
    logger.info("SaveAddressCollector: validate_save_address called")
    userdata = context.session.userdata
    
    street = (
        getattr(userdata, "customer_street_address", None) or 
        getattr(userdata, "customer_address_raw", None)
    )
    city = getattr(userdata, "customer_city", None)
    state = getattr(userdata, "customer_state", None)

    if not street:
        logger.error("validate_save_address called but no address found")
        return

    if street and city and state:
        await context.session.say(
            f"To confirm, the address is {street}, and in {city}, {state}, correct?",
            allow_interruptions=True
        )
    elif street and city:
        await context.session.say(
            f"To confirm, the address is {street}, and in {city}, correct?",
            allow_interruptions=True
        )
    else:
        await context.session.say(
            f"To confirm, the address is {street}, correct?",
            allow_interruptions=True
        )
    
    logger.info(f"SaveAddressCollector: Asking for confirmation of address: {street}, {city}, {state}")

@function_tool()
async def on_save_address_confirmed(context: RunContext_T) -> Agent:
    """
    Called when user confirms the address is correct.
    Proceed to EmailCollector with address stored.
    
    Returns:
        The next agent to transfer to
    """
    userdata = context.userdata
    userdata.address_confirmed = True
    userdata.save_address_provided = True
    
    logger.info(f"SaveAddressCollector: Address confirmed, proceeding to EmailCollector")
    
    # Route to EmailCollector
    return AgentRegistry.get_agent("emailcollector")

@function_tool()
async def on_save_address_not_confirmed(context: RunContext_T) -> Agent:
    """
    Called when customer doesn't confirm the address they provided.
    Clear the address and proceed to CourtesyClose.
    
    Returns:
        The next agent to transfer to
    """
    userdata = context.userdata
    
    # Clear the address since it wasn't confirmed
    userdata.customer_street_address = None
    userdata.customer_city = None
    # Note: We DON'T clear customer_state here because it may have been set from zip code
    userdata.address_confirmed = False
    userdata.save_address_provided = False
    userdata.address_collection_failed = True
    
    logger.info("SaveAddressCollector: Address not confirmed, clearing address and proceeding to CourtesyClose")
    
    # Route to CourtesyClose
    return AgentRegistry.get_agent("courtesyclose")

@function_tool()
async def on_save_address_not_provided(context: RunContext_T) -> Agent:
    """
    Called when customer refuses to provide address.
    Mark as not provided and proceed to CourtesyClose.
    
    IMPORTANT: This should be called immediately after saying "Thank you."
    Do not wait for any additional user input.
    
    Returns:
        The next agent to transfer to
    """
    userdata = context.userdata
    
    # Clear all address fields
    userdata.customer_street_address = None
    userdata.customer_city = None
    # Note: We DON'T clear customer_state here because it may have been set from zip code
    userdata.save_address_provided = False
    userdata.address_collection_failed = True
    
    logger.info("SaveAddressCollector: Address not provided/refused, proceeding to CourtesyClose")
    
    # Route to CourtesyClose
    return AgentRegistry.get_agent("courtesyclose")