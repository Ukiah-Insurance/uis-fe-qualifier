import logging
import os
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .tools import (
    update_save_gender,
    validate_save_gender,
    on_save_gender_confirmed,
    on_save_gender_not_confirmed,
    on_save_gender_not_provided,
    handle_presence_acknowledgment
)
from .prompts import SAVE_GENDER_REQUEST_MESSAGE_SELF, SAVE_GENDER_REQUEST_MESSAGE_OTHER
from agents.shared.tools.common_tools import (
    update_zip,
    update_contact_information,
    update_date_of_birth,
    handle_off_track_question
)

logger = logging.getLogger("mutual-qualifier")

@register_agent("savegendercollector")
class SaveGenderCollector(BaseAgent):
    def __init__(self) -> None:
        current_dir = os.path.dirname(__file__)
        
        fallback_instructions = """
You are the Save Gender Collector Agent.
Your job:
1. Ask for gender one more time (second and final attempt)
2. If male/female provided, validate and confirm
3. If non-binary, say thank you and proceed
4. If not provided, proceed anyway
5. Always check eligibility and route to appropriate next agent
"""
        
        instructions = self.load_instructions(current_dir, fallback_instructions)
        
        super().__init__(
            instructions=instructions,
            tools=[
                handle_presence_acknowledgment,  # MUST be first - handles "Are you still there?" responses
                update_save_gender,
                validate_save_gender,
                on_save_gender_confirmed,
                on_save_gender_not_confirmed,
                on_save_gender_not_provided,
                update_zip,
                update_contact_information,
                update_date_of_birth,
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
            prompt = SAVE_GENDER_REQUEST_MESSAGE_SELF
        else:
            prompt = SAVE_GENDER_REQUEST_MESSAGE_OTHER
        
        await self.session.say(prompt, allow_interruptions=False)