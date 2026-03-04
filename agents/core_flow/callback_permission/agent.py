import logging
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .prompts import TCPA_CONSENT_MESSAGE
# DATA-15153: Removed on_tcpa_authorization_yes, on_tcpa_authorization_no (STATE 8A removed)
from .tools import on_tcpa_consent_yes, on_tcpa_consent_no, on_tcpa_explicit_consent_needed
from agents.shared.tools.common_tools import update_zip,update_contact_information,handle_off_track_question

logger = logging.getLogger("mutual-qualifier")

@register_agent("callbackpermission")
class CallbackPermission(BaseAgent):
    def __init__(self):
        # Load instructions from the markdown file
        import os
        current_dir = os.path.dirname(__file__)
        
        fallback_instructions = """Your only task is to obtain the caller's permission to be contacted (TCPA consent)."""
        instructions = self.load_instructions(current_dir, fallback_instructions)
            
        super().__init__(
            instructions=instructions,
            tools=[on_tcpa_consent_yes, on_tcpa_consent_no, on_tcpa_explicit_consent_needed, update_zip, update_contact_information, handle_off_track_question]
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        
        # Check if this is a mid-flow TCPA update
        if hasattr(userdata, 'customer_update_tcpa_consent') and userdata.customer_update_tcpa_consent:
            logger.info("Mid-flow TCPA consent update requested")
            # Don't reset the flag here, we'll handle it after consent is collected
        
        # DATA-15153: Always use SELF TCPA consent message, even when calling for someone else
        logger.info("Using SELF TCPA consent message")
                
        await self.session.say(TCPA_CONSENT_MESSAGE, allow_interruptions=False)
