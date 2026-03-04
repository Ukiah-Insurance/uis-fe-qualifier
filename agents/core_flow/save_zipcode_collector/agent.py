import logging
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .prompts import ZIPCODE_REQUEST_MESSAGE, ZIPCODE_REQUEST_OTHER_MESSAGE
from .tools import validate_zipcode, on_zipcode_provided_and_state_determined, on_zipcode_not_given, update_zip

logger = logging.getLogger("mutual-qualifier")

@register_agent("savezipcodecollector")
class SaveZipCodeCollector(BaseAgent):
    def __init__(self) -> None:
        # Load instructions from the markdown file
        import os
        current_dir = os.path.dirname(__file__)
        
        fallback_instructions = """You are a Voice AI Qualifier. Your single objective is to obtain and confirm the caller's 5-digit U.S. ZIP code."""
        instructions = self.load_instructions(current_dir, fallback_instructions)
            
        super().__init__(
            instructions=instructions,
            tools=[update_zip, validate_zipcode, on_zipcode_provided_and_state_determined, on_zipcode_not_given
]
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()

        caller_for_self = getattr(userdata, "customer_calling_for_self", None)

        # ---------------------------------------------
        # Logging and prompt selection
        # ---------------------------------------------
        if caller_for_self is True:
            logger.info("ZipCodeCapture: Caller is requesting coverage for SELF.")
            prompt = ZIPCODE_REQUEST_MESSAGE   # typically "What is your ZIP code?"

        elif caller_for_self is False:
            logger.info("ZipCodeCapture: Caller is requesting coverage for SOMEONE ELSE.")
            prompt = ZIPCODE_REQUEST_OTHER_MESSAGE

        else:
            logger.info("ZipCodeCapture: customer_calling_for_self flag is NOT SET. Using default ZIP prompt.")
            prompt = ZIPCODE_REQUEST_MESSAGE

        await self.session.say(
            prompt,
            allow_interruptions=False
        )
