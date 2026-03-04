import logging
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from agents.shared.user_data import UserData

logger = logging.getLogger("mutual-qualifier")

RunContext_T = RunContext[UserData]

# @function_tool()
# async def on_tcpa_consent_given(context: RunContext_T):
#     """Use this tool to indicate that consent has been given and proceed to transfer permission."""
#     userdata = context.userdata
#     userdata.customer_tcpa_consent = True

#     logger.info("TCPA consent given - proceeding to transfer permission")

#     # Route to TransferPermissionAgent which will ask permission and handle warm transfer
#     from agents.registry import AgentRegistry
#     return AgentRegistry.get_agent("dobcollector")

@function_tool()
async def on_tcpa_consent_yes(context: RunContext_T):
    userdata = context.userdata
    userdata.customer_tcpa_consent = True

    logger.info("STATE 8: TCPA consent = YES")

    # Check if this is a mid-flow update
    if hasattr(userdata, 'customer_update_tcpa_consent') and userdata.customer_update_tcpa_consent:
        logger.info("Mid-flow TCPA consent granted - returning to previous agent")
        userdata.customer_update_tcpa_consent = False
        
        # Return to previous agent
        if userdata.prev_agent:
            prev_agent_class = userdata.prev_agent.__class__.__name__.lower()
            userdata.prev_agent = None
            
            # Notify user of update
            await context.session.say(
                "Thank you. Your consent has been updated. Let's continue where we left off.",
                allow_interruptions=False
            )
            
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent(prev_agent_class)
    
    # DATA-15153: STATE 8A removed - no longer asking for authorization on behalf of someone else
    # if not userdata.customer_calling_for_self:
    #     await context.session.say(
    #         "Do you have the authority to provide consent on their behalf?",
    #         allow_interruptions=False,
    #     )
    #     return

    # DATA-15153: Authorization not collected since STATE 8A was removed
    userdata.customer_tcpa_authorization = None
    logger.info("Routing to dobcollector")

    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("dobcollector")

@function_tool()
async def on_tcpa_consent_no(context: RunContext_T):
    userdata = context.userdata
    userdata.customer_tcpa_consent = False
    userdata.customer_tcpa_authorization = False

    logger.info("STATE 8: TCPA consent = NO")
    
    # Check if this is a mid-flow update
    if hasattr(userdata, 'customer_update_tcpa_consent') and userdata.customer_update_tcpa_consent:
        logger.info("Mid-flow TCPA consent revoked - returning to previous agent")
        userdata.customer_update_tcpa_consent = False
        
        # Return to previous agent
        if userdata.prev_agent:
            prev_agent_class = userdata.prev_agent.__class__.__name__.lower()
            userdata.prev_agent = None
            
            # Notify user of update
            await context.session.say(
                "I understand. Your consent preference has been updated. Let's continue where we left off.",
                allow_interruptions=False
            )
            
            from agents.registry import AgentRegistry
            return AgentRegistry.get_agent(prev_agent_class)
    
    logger.info("Routing to dobcollector (consent denied)")

    from agents.registry import AgentRegistry
    return AgentRegistry.get_agent("dobcollector")

# DATA-15153: STATE 8A removed - authorization functions no longer needed
# @function_tool()
# async def on_tcpa_authorization_yes(context: RunContext_T):
#     userdata = context.userdata
#     userdata.customer_tcpa_authorization = True

#     logger.info("STATE 8A: TCPA authorization = YES")
#     logger.info("Routing to dobcollector")

#     from agents.registry import AgentRegistry
#     return AgentRegistry.get_agent("dobcollector")

# @function_tool()
# async def on_tcpa_authorization_no(context: RunContext_T):
#     userdata = context.userdata
#     userdata.customer_tcpa_authorization = False

#     logger.info("STATE 8A: TCPA authorization = NO")
#     logger.info("Routing to dobcollector")

#     from agents.registry import AgentRegistry
#     return AgentRegistry.get_agent("dobcollector")


@function_tool()
async def on_tcpa_explicit_consent_needed(context: RunContext_T) -> None:
    """Use this tool to indicate that an explicit consent is needed."""
    from ..callback_permission.prompts import EXPLICIT_CONSENT_REQUEST

    # DATA-15153: Always use SELF explicit consent message, even when calling for someone else
    logger.info("Using SELF explicit consent request")

    await context.session.say(EXPLICIT_CONSENT_REQUEST, allow_interruptions=False)


