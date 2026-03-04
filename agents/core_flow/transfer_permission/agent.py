import logging
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .tools import initiate_warm_transfer, on_transfer_declined

logger = logging.getLogger("mutual-qualifier")

@register_agent("transferpermissionagent")
class TransferPermissionAgent(BaseAgent):
    """
    This agent is responsible to transfer the caller to a licensed insurance agent without asking permission.
    """
    def __init__(self):
        # Load instructions from the markdown file
        import os
        current_dir = os.path.dirname(__file__)
        
        fallback_instructions = """You are Voice Qualifier AI. Your task is to responsible to transfer the caller to a licensed insurance agent.."""
        instructions = self.load_instructions(current_dir, fallback_instructions)
            
        super().__init__(
            instructions=instructions,
            tools=[initiate_warm_transfer, on_transfer_declined]
        )

    async def on_enter(self) -> None:
        userdata = self.session.userdata
        self.session.userdata.call_end_stage = self.__class__.__name__.lower()
        
        # Directly initiate warm transfer
        logger.info("TransferPermissionAgent entered - initiating warm transfer")
        
        # Create a minimal context object with the session
        class TransferContext:
            def __init__(self, session):
                self.session = session
                self.userdata = session.userdata
        
        context = TransferContext(self.session)
        
        # Call the transfer tool directly
        try:
            await initiate_warm_transfer(context)
        except Exception as e:
            logger.error(f"Failed to initiate warm transfer: {e}")
            # Fallback to error handling
            await self.session.say(
                "I apologize, but I'm having trouble connecting you right now. "
                "Please call us back at 800-364-4016 to speak with a licensed agent. Thank you.",
                allow_interruptions=False
            )
        # # Get the need choice for customized message
        # need_choice = userdata.need_choice or "find a plan that may help you"

        # # Map need_choice to "Need 1.2" format from script
        # need_map = {
        #     "lower_costs": "find a plan that may help lower your healthcare costs",
        #     "allowances": "see what plans are available that may include allowances",
        #     "coverage": "find a plan with additional benefits like dental or vision",
        #     "multiple": "find a plan that may help lower your costs and provide additional benefits for you"
        # }

        # need_text = need_map.get(need_choice, "find a plan that may help you")

        # await self.session.say(
        #     f"OK. Let's  go ahead and connect you with a licensed insurance agent, so they can discuss your Medicare Advantage options and see if you can {need_text}. Is that ok?",
        #     allow_interruptions=False
        # )