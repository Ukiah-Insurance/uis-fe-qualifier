import logging
import os
from typing import Optional, List
from livekit.agents.voice import Agent, RunContext
from livekit.agents import llm
from .user_data import UserData
from .tools.common_tools import (
    other_language_detected,
    revoke_recording_consent,
    reenter_contact_name_details,
    update_customer_calling_for_self,
    get_faq_instructions,
    update_tcpa_consent,
    existing_customer_detected
)

logger = logging.getLogger("mutual-qualifier")

RunContext_T = RunContext[UserData]

class BaseAgent(Agent):
    def __init__(self, instructions=None, tools=None, **kwargs):
        # Add common tools to whatever tools are passed in
        all_tools = [
            other_language_detected,

            revoke_recording_consent,
            reenter_contact_name_details,
            update_customer_calling_for_self,
            update_tcpa_consent,
            existing_customer_detected
        ]
        if tools:
            all_tools.extend(tools)
        super().__init__(instructions=instructions, tools=all_tools, **kwargs)
    
    @staticmethod
    def load_instructions(agent_dir_path: str, fallback_instructions: str = "") -> str:
        """Load instructions from instructions.md file in the agent directory"""
        instructions_path = os.path.join(agent_dir_path, "instructions.md")
        
        try:
            with open(instructions_path, "r", encoding="utf-8") as f:
             return f.read()

        except FileNotFoundError:
            logger.warning(f"Instructions file not found: {instructions_path}")
            return fallback_instructions

    async def on_enter(self) -> None:
        agent_name = self.__class__.__name__
        logger.info(f"entering task {agent_name}")

        KB_and_language_detection_prompt = """

            **IMPORTANT LANGUAGE INSTRUCTIONS**

            1. If the caller speaks any language other than English use the 'other_language_detected' tool to inform the caller that we only support English.
            2. Ensure that you call the tool **only if you are confident that the speaker is not speaking English**.
            3. The Tool will call A Language detection service which will return the Language detected. The tool will end the call if language returned is not english
            4. If it Returns English, Continue with the conversation. Ensure you check the Common Intructions before framing your response
            5. **Do not use the 'other_language_detected' tool for single-word inputs, short utterances, or brief responses that could be affected by accent or speech recognition errors**.
            6. **Proper nouns or short responses that may appear in a non-English script due to transcription errors should still be treated as valid English unless the user is clearly speaking in another language**.
            7. **Use the 'other_language_detected' tool only when the user consistently speaks full sentences in a clearly non-English language**.

            **IMPORTANT RECORDING CONSENT INSTRUCTIONS**

            1. If the caller says something like "I don't want this call recorded" or "Stop recording me", use the `revoke_recording_consent` tool.
            2. This tool will transfer the call to a SaveRecordingConsentCollector Agent to confirm recording consent again.
            3. If confirmed, the call will continue from where it left off.
            4. If the user refuses again, the call will end.
            5. Use this tool only when the caller **clearly** indicates they are revoking their recording consent.

            **IMPORTANT CONTACT NAME CORRECTION INSTRUCTIONS**

            1. If the caller says something like "I want to change my name", "I want to change my firt name" or "I want to change my last name" use the `reenter_contact_name_details` tool.
            2. This will transfer the call to the ContactNameCollector agent to re-collect first and last name.
            3. Once the names are updated, the flow will return to the agent where it left off. Do not say anything further to the caller.
            4. Use this tool only when the caller clearly indicates they want to update their first name, last name or both.

            **CRITICAL: HANDLING "CALLING FOR SELF" CHANGES MID-FLOW**

            You MUST listen for statements indicating the caller is changing who they're calling for. This can happen at ANY point.

            Use the `update_customer_calling_for_self` tool IMMEDIATELY when the user says:

            **Switching to SELF (pass True):**
            - "I'm actually calling for myself" / "Actually, it's for me"
            - "Sorry, I meant for myself" / "This is for my own insurance"
            - "I need insurance for myself" / "Not for someone else, for me"
            - "Wait, I'm calling about myself" / "Let me clarify, this is for me"

            **Switching to SOMEONE ELSE (pass False):**
            - "I'm actually calling for someone else" / "Actually, it's for my mother/father/spouse"
            - "Sorry, I meant for someone else" / "This is for another person"
            - "I'm calling on behalf of someone" / "Not for me, for someone else"
            - "Wait, this is for my mom/dad/wife/husband" / "Let me clarify, I'm calling for my [relation]"

            IMPORTANT: When you call this tool, if it's a change, ALL previously collected personal information will be RESET and the flow will restart from name collection.

            **IMPORTANT TCPA CONSENT CHANGE INSTRUCTIONS**

            1. If the caller wants to REVOKE their TCPA consent (callback permission) mid-call, use the `update_tcpa_consent` tool.
               Examples: "I want to revoke my consent", "I don't want to be called", "Remove my TCPA consent", "I withdraw my permission"
            2. If the caller wants to GRANT TCPA consent after initially refusing, use the `update_tcpa_consent` tool.
               Examples: "Actually, you can call me", "I changed my mind about the consent", "I want to give permission now"
            3. This tool will transfer to the CallbackPermission agent to handle the consent update properly.
            4. After the consent is updated, the call will continue from where it left off.
            5. Do NOT just tell them to call customer service - use the tool to handle it immediately.

            **IMPORTANT: OFF-TRACK QUESTION & COMPLAINT HANDLING**

            When the caller asks a question or makes a statement not directly related to the current step, follow this priority order:

            **Priority 1 - FAQ Check (HIGHEST PRIORITY):**
            - If the caller asks a question that matches ANY FAQ topic (complaints, coverage questions, eligibility, etc.), respond with the EXACT scripted FAQ answer from your system prompt
            - After providing the FAQ response, seamlessly continue with your primary task
            - FAQ questions are NOT off-track - they should be answered immediately
            - Examples: "I have a complaint", "What does this cover?", "How much does it cost?"

            **Priority 2 - Customer Service Transfer:**
            - ONLY call `existing_customer_detected` if the caller EXPLICITLY states they are an existing customer or explicitly asks to talk with customer service about their existing policy/account
            - Examples: "I'm already a customer", "I need help with my existing policy"
            - DO NOT call this for complaints, general questions, or new customer inquiries

            **Priority 3 - Off-Track Questions:**
            - ONLY if the question is NOT in the FAQ system AND the caller does not want customer service, then call `handle_off_track_question` (if available in your tools)
            - This is the LAST resort after checking FAQ and customer service routes

            """
        
        userdata: UserData = self.session.userdata
        chat_ctx = self.chat_ctx.copy()

        # add the previous agent's chat history to the current agent
        llm_model = self.llm or self.session.llm
        if userdata.prev_agent and not isinstance(llm_model, llm.RealtimeModel):
            # only add chat history for non-realtime models for now
            # OpenAI realtime model may response in text mode when text chat context loaded
            # https://community.openai.com/t/trouble-loading-previous-messages-with-realtime-api
            items_copy = self._truncate_chat_ctx(
                userdata.prev_agent.chat_ctx.items, keep_function_call=True
            )
            existing_ids = {item.id for item in chat_ctx.items}
            items_copy = [item for item in items_copy if item.id not in existing_ids]
            chat_ctx.items.extend(items_copy)

        # add an instructions including the user data as a system message
        chat_ctx.add_message(
            role="system",
            content=f"You are {agent_name} agent. {KB_and_language_detection_prompt}. Current user data is {userdata.summarize()}",
        )
        await self.update_chat_ctx(chat_ctx)
        self.session.generate_reply(tool_choice="none")

    async def _transfer_to_agent(self, name: str, context: RunContext_T) -> Agent:
        userdata = context.userdata
        current_agent = context.session.current_agent
        next_agent = userdata.agents[name]
        userdata.prev_agent = current_agent

        return next_agent

    def _truncate_chat_ctx(
        self,
        items: list[llm.ChatItem],
        keep_last_n_messages: int = 100,
        keep_system_message: bool = True,
        keep_function_call: bool = False,
    ) -> list[llm.ChatItem]:
        """Truncate the chat context to keep the last n messages."""

        def _valid_item(item: llm.ChatItem) -> bool:
            if not keep_system_message and item.type == "message" and item.role == "system":
                return False
            if not keep_function_call and item.type in [
                "function_call",
                "function_call_output",
            ]:
                return False
            return True

        new_items: list[llm.ChatItem] = []
        for item in reversed(items):
            if _valid_item(item):
                new_items.append(item)
            if len(new_items) >= keep_last_n_messages:
                break
        new_items = new_items[::-1]

        # the truncated items should not start with function_call or function_call_output
        while new_items and new_items[0].type in ["function_call", "function_call_output"]:
            new_items.pop(0)

        return new_items

    # LLM Node Interception for FAQ Handling
    async def llm_node(
        self,
        chat_ctx,  
        tools,
        model_settings
    ):
        """Intercept LLM processing to inject FAQ instructions on every turn"""
        try:
            # Create enhanced context with FAQ instructions
            enhanced_ctx = chat_ctx.copy()
            
            # Get current user data for FAQ variable substitution
            userdata = getattr(self.session, 'userdata', None)
            if userdata:
                # Inject FAQ instructions as the last system message (highest priority)
                faq_instructions = get_faq_instructions(userdata)
                if faq_instructions:
                    enhanced_ctx.add_message(
                        role="system", 
                        content=faq_instructions
                    )
                    logger.info("✅ FAQ instructions injected into LLM context")
                    logger.debug(f"FAQ instructions length: {len(faq_instructions)} chars")
                else:
                    logger.warning("❌ No FAQ instructions generated")
            else:
                logger.warning("❌ No userdata available for FAQ instructions")
            
            # Process with enhanced context using default LLM node
            async for chunk in Agent.llm_node(self, enhanced_ctx, tools, model_settings):
                yield chunk
                
        except Exception as e:
            logger.error(f"LLM node interception failed: {e}")
            # Fallback to default processing
            async for chunk in Agent.llm_node(self, chat_ctx, tools, model_settings):
                yield chunk