import logging
import os
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .tools import (
    update_save_address,
    validate_save_address,
    on_save_address_confirmed,
    on_save_address_not_confirmed,
    on_save_address_not_provided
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

@register_agent("saveaddresscollector")
class SaveAddressCollector(BaseAgent):
    def __init__(self) -> None:
        current_dir = os.path.dirname(__file__)

        fallback_instructions = """
You are the Save Address Collector Agent.
This is the SECOND and FINAL attempt to collect the address.
Your job:
1. Ask for the address one more time
2. If provided, confirm it
3. If confirmed, proceed to EmailCollector
4. If not confirmed or refused, proceed to CourtesyClose
"""

        instructions = self.load_instructions(current_dir, fallback_instructions)

        super().__init__(
            instructions=instructions,
            tools=[
                update_save_address,
                validate_save_address,
                on_save_address_confirmed,
                on_save_address_not_confirmed,
                on_save_address_not_provided,
                update_zip,
                update_contact_information,
                update_date_of_birth,
                update_gender,
                handle_off_track_question
            ]
        )

    async def on_enter(self) -> None:
        """Entry point when SaveAddressCollector becomes active."""
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()

        caller_for_self = getattr(userdata, "customer_calling_for_self", None)

        # Determine the appropriate prompt based on caller context
        if caller_for_self is True:
            logger.info("SaveAddressCollector: Caller is requesting coverage for SELF.")
            prompt = "May I please have your street address and city?"
        elif caller_for_self is False:
            logger.info("SaveAddressCollector: Caller is requesting coverage for SOMEONE ELSE.")
            prompt = "May I please have the street address and city of the person you're looking to insure?"
        else:
            logger.info("SaveAddressCollector: customer_calling_for_self flag is NOT SET. Using default prompt.")
            prompt = "May I please have the street address and city?"

        await self.session.say(prompt, allow_interruptions=False)