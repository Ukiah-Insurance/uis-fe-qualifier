import logging
import os
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .tools import (
    update_save_dob,
    validate_save_dob,
    on_save_dob_confirmed,
    on_save_dob_not_confirmed,
    on_save_dob_not_provided,
    proceed_to_next_stage,
    handle_presence_acknowledgment
)
from .prompts import DOB_REQUEST_MESSAGE_SELF, DOB_REQUEST_MESSAGE_OTHER
from agents.shared.tools.common_tools import (
    update_zip,
    update_contact_information,
    handle_off_track_question
)

logger = logging.getLogger("mutual-qualifier")

@register_agent("savedobcollector")
class SaveDOBCollector(BaseAgent):
    def __init__(self) -> None:
        current_dir = os.path.dirname(__file__)
        
        fallback_instructions = """
You are the Save DOB Collector Agent.
Your job:
1. Ask for the caller's date of birth one more time (this is the second and final attempt)
2. If they provide DOB, validate and confirm it
3. If they refuse or don't provide DOB, mark it as not provided and proceed
4. Always proceed to the next stage (GenderCollector) after this attempt
"""
        
        instructions = self.load_instructions(current_dir, fallback_instructions)
        
        super().__init__(
            instructions=instructions,
            tools=[
                update_save_dob,
                validate_save_dob,
                on_save_dob_confirmed,
                on_save_dob_not_confirmed,
                on_save_dob_not_provided,
                proceed_to_next_stage,
                handle_presence_acknowledgment,
                update_zip,
                update_contact_information,
                handle_off_track_question
            ]
        )
    
    async def on_enter(self) -> None:
        userdata = self.session.userdata
        userdata.call_end_stage = self.__class__.__name__.lower()
        
        # Check if caller is calling for self or someone else
        calling_for_self = getattr(userdata, "customer_calling_for_self", True)
        
        # Select appropriate prompt based on who they're calling for
        if calling_for_self:
            prompt = DOB_REQUEST_MESSAGE_SELF
        else:
            prompt = DOB_REQUEST_MESSAGE_OTHER
        
        await self.session.say(prompt, allow_interruptions=False)