import logging
from agents.shared.base_agent import BaseAgent
from agents.registry import register_agent
from .tools import request_customer_service, customer_service_repeat, customer_service_no_close
from .prompts import PROMPT_MESSAGE

logger = logging.getLogger("mutual-qualifier")

# @register_agent("customerservicetransferagent")
# class CustomerServiceTransferAgent(BaseAgent):
#     """
#     This agent is responsible for transferring the caller to customer service 
#     without asking permission. The cold transfer is initiated automatically.
#     """
#     def __init__(self):
#         # Load instructions from the markdown file
#         import os
#         current_dir = os.path.dirname(__file__)
        
#         fallback_instructions = """You are Voice Qualifier AI. Your task is to transfer the caller to customer service."""
#         instructions = self.load_instructions(current_dir, fallback_instructions)
            
#         super().__init__(
#             instructions=instructions,
#             tools=[request_customer_service]
#         )

#     async def on_enter(self) -> None:
#         userdata = self.session.userdata
#         self.session.userdata.call_end_stage = self.__class__.__name__.lower()
        
#         # Directly initiate cold transfer to customer service
#         logger.info("CustomerServiceTransferAgent entered - initiating cold transfer")
        
#         # Create a minimal context object with the session
#         class TransferContext:
#             def __init__(self, session):
#                 self.session = session
#                 self.userdata = session.userdata
        
#         context = TransferContext(self.session)
        
#         # Call the transfer tool directly
#         try:
#             await request_customer_service(context)
#         except Exception as e:
#             logger.error(f"Failed to initiate customer service transfer: {e}")
#             # Fallback to error handling
#             await self.session.say(
#                 "I apologize, but I'm having trouble connecting you right now. "
#                 "Please call us back at 800-364-4016 to reach customer service. Thank you.",
#                 allow_interruptions=False
#             )

@register_agent("customerservicetransferagent")
class CustomerServiceTransferAgent(BaseAgent):
        """
        This agent asks permission before transferring to customer service.
        """

        def __init__(self):
            super().__init__(
                instructions=(
                    "Ask the caller whether they want the information repeated "
                    "or want to be transferred to customer service. "
                    "Transfer ONLY if the caller explicitly agrees."
                ),
                tools=[request_customer_service, customer_service_repeat, customer_service_no_close]
            )

        async def on_enter(self) -> None:
            logger.info("CustomerServiceTransferAgent entered")
            self.session.userdata.call_end_stage = self.__class__.__name__.lower()

            # Play customer service information and ask about transfer
            logger.info("Playing customer service information")
            await self.session.say(
                PROMPT_MESSAGE,
                allow_interruptions=True
            )

        async def on_user_message(self, message: str) -> None:
            normalized = message.lower()

            # YES → initiate transfer
            if any(word in normalized for word in ["yes", "transfer", "connect", "okay", "sure"]):
                logger.info("Caller accepted customer service transfer")
                await request_customer_service(self.session.context)
                return

            # REPEAT → repeat info
            if "repeat" in normalized:
                await customer_service_repeat(self.session.context)
                return

            # NO → polite close
            if any(word in normalized for word in ["no", "not now", "don't", "do not"]):
                await customer_service_no_close(self.session.context)
                return

            # Fallback
            await self.session.say(
                "Would you like me to repeat the information, or would you like to be transferred?",
                allow_interruptions=True
            )