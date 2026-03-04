import logging
import os
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .tools import (
    update_address,
    validate_address,
    on_address_confirmed,
    on_address_not_confirmed,
    on_address_not_given
)
from .prompts import ADDRESS_REQUEST_MESSAGE
from agents.shared.tools.common_tools import (
    update_zip,
    update_contact_information,
    update_date_of_birth,
    update_gender,
    handle_off_track_question
)

logger = logging.getLogger("mutual-qualifier")


@register_agent("addresscollector")
class AddressCollector(BaseAgent):
    def __init__(self) -> None:
        current_dir = os.path.dirname(__file__)

        fallback_instructions = """
You are the Address Collector Agent.
Ask for the caller’s (or insured person’s) street address and city.
Parse and store street, city, and state. Confirm the address with the caller,
then route to the EmailCollector agent.
"""

        instructions = self.load_instructions(current_dir, fallback_instructions)

        super().__init__(
            instructions=instructions,
            tools=[
                update_address,
                validate_address,
                on_address_confirmed,
                on_address_not_confirmed,
                on_address_not_given,
                update_zip,
                update_contact_information,
                update_date_of_birth,
                update_gender,
                handle_off_track_question
            ],
        )

    async def on_enter(self) -> None:
        """Entry point when AddressCollector becomes active."""
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()

        caller_for_self = getattr(userdata, "customer_calling_for_self", None)

        # -------------------------------
        # Add logger.info output
        # -------------------------------
        if caller_for_self is True:
            logger.info("AddressCollector: Caller is requesting coverage for SELF.")
            prompt = "May I please have your street address and city?"
        elif caller_for_self is False:
            logger.info("AddressCollector: Caller is requesting coverage for SOMEONE ELSE.")
            prompt = "May I please have the street address and city of the person you’re looking to insure?"
        else:
            logger.info("AddressCollector: customer_calling_for_self flag is NOT SET (None). Using fallback prompt.")
            prompt = "May I please have the street address and city?"

        await self.session.say(prompt, allow_interruptions=False)
