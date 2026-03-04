import logging
from typing import Annotated
from pydantic import Field
from livekit.agents.llm import function_tool
from livekit.agents.voice import RunContext
from datetime import datetime

from agents.shared.user_data import UserData
from agents.registry import AgentRegistry

logger = logging.getLogger("gendercollector")

RunContext_T = RunContext[UserData]

# ----------------------------------------------------------------------
# AGE ELIGIBILITY MATRIX
# ----------------------------------------------------------------------
AGE_ELIGIBILITY_MATRIX = {
    "DC": {"min_age": 55, "max_age_male": 85, "max_age_female": 85},
    "MN": {"min_age": 50, "max_age_male": 75, "max_age_female": 75},
    "MO": {"min_age": 50, "max_age_male": 75, "max_age_female": 75},
    "NJ": {"min_age": 50, "max_age_male": 77, "max_age_female": 82},
    "PA": {"min_age": 56, "max_age_male": 85, "max_age_female": 85},
    "DEFAULT": {"min_age": 50, "max_age_male": 85, "max_age_female": 85},
}

# ----------------------------------------------------------------------
# UTILITY – CALCULATE AGE FROM DOB
# ----------------------------------------------------------------------
def calculate_age_from_dob(dob_string: str) -> int:
    """Calculate age from date of birth string. Expected format: YYYY-MM-DD"""
    try:
        dob = datetime.strptime(dob_string, "%Y-%m-%d")
        today = datetime.now()
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        logger.info(f"Calculated age: {age} from DOB: {dob_string}")
        return age
    except Exception as e:
        logger.error(f"Failed to calculate age from DOB '{dob_string}': {e}")
        return None

# ----------------------------------------------------------------------
# UTILITY – CHECK AGE ELIGIBILITY
# ----------------------------------------------------------------------
def check_age_eligibility(state: str, age: int, gender: str = None) -> bool:
    rules = AGE_ELIGIBILITY_MATRIX.get(state, AGE_ELIGIBILITY_MATRIX["DEFAULT"])
    
    min_age = rules["min_age"]
    
    if gender:
        g = gender.lower()
        if g in ("male", "m"):
            max_age = rules["max_age_male"]
        elif g in ("female", "f"):
            max_age = rules["max_age_female"]
        else:
            max_age = min(rules["max_age_male"], rules["max_age_female"])
    else:
        max_age = min(rules["max_age_male"], rules["max_age_female"])
    
    return min_age <= age <= max_age

# ----------------------------------------------------------------------
# UTILITY – UPDATE CUSTOMER_ELIGIBLE FLAG
# ----------------------------------------------------------------------
def update_customer_eligible_flag(userdata: UserData):
    """Update customer_eligible flag based on state, age, and TCPA consent."""
    
    state_valid = getattr(userdata, "customer_state_valid", None)
    valid_age = getattr(userdata, "customer_valid_age", None)
    tcpa_consent = getattr(userdata, "customer_tcpa_consent", None)
    
    logger.info(
        f"Updating customer_eligible | "
        f"state_valid={state_valid}, valid_age={valid_age}, tcpa_consent={tcpa_consent}"
    )
    
    # If ANY condition fails → NOT eligible
    if state_valid is False or valid_age is False or tcpa_consent is False:
        userdata.customer_eligible = False
        logger.info("customer_eligible = False")
        return
    
    # If ALL conditions pass → Eligible
    if state_valid is True and valid_age is True and tcpa_consent is True:
        userdata.customer_eligible = True
        logger.info("customer_eligible = True")
        return
    
    # Otherwise → Unknown / incomplete
    userdata.customer_eligible = None
    logger.info("customer_eligible = None (incomplete data)")

# ----------------------------------------------------------------------
# MAIN TOOLS
# ----------------------------------------------------------------------
@function_tool()
async def update_gender(
    gender: Annotated[str, Field(description="""CRITICAL: Only pass 'm', 'f', or 'n' based on EXACT interpretation:

- 'm' ONLY for CLEAR male responses: 'male', 'man', 'gentleman', 'boy', 'guy', 'he/him', 'masculine'
- 'f' ONLY for CLEAR female responses: 'female', 'woman', 'lady', 'girl', 'gal', 'she/her', 'feminine'  
- 'n' ONLY for EXPLICIT non-binary/refusal: 'non-binary', 'trans', 'transgender', 'they/them', 'prefer not to say', 'don't want to identify', 'neither', 'other'

DO NOT pass 'n' for unclear/unrelated responses like 'meal', 'blue', 'yes', 'maybe', random sounds, etc.
For ANY unclear response, still call this function but the tool will detect it's invalid and route to SaveGenderCollector.""")],
    context: RunContext_T
):
    """
    Store the customer's gender (first attempt).
    Pass ONLY 'm', 'f', or 'n' based on interpretation.
    """
    logger.info("GenderCollector: update_gender called")
    userdata = context.userdata
    
    user_input = gender.strip().lower()
    logger.info(f"GenderCollector: Raw input from LLM: '{user_input}'")
    
    # Validate that LLM passed exactly 'm', 'f', or 'n'
    if user_input not in ["m", "f", "n"]:
        logger.error(f"❌ INVALID LLM INPUT: '{user_input}' - LLM should only pass 'm', 'f', or 'n'")
        logger.warning(f"Routing to SaveGenderCollector due to invalid LLM input")
        userdata.customer_gender = None  # Don't store anything
        return AgentRegistry.get_agent("savegendercollector")
    
    if user_input == "m":
        userdata.customer_gender = "M"
        logger.info("✅ Stored gender = Male")
        return "Gender stored as male."
        
    elif user_input == "f":
        userdata.customer_gender = "F"
        logger.info("✅ Stored gender = Female")
        return "Gender stored as female."
        
    elif user_input == "n":
        # Non-binary - store and say thank you
        userdata.customer_gender = "N"
        logger.info("✅ Non-binary gender identified")
        
        await context.session.say("Thank you!", allow_interruptions=False)
        
        # Check eligibility and route
        return await check_eligibility_and_route(context)


@function_tool()
async def validate_gender(context: RunContext_T):
    """Validate and confirm the gender."""
    logger.info("GenderCollector: validate_gender called")
    
    userdata = context.userdata
    gender = getattr(userdata, "customer_gender", None)
    
    if not gender or gender in ["N", "U"]:
        # Non-binary or undefined - skip validation
        return await check_eligibility_and_route(context)
    
    spoken_gender = {
        "M": "male",
        "F": "female"
    }.get(gender, "unspecified")
    
    # Check if caller is calling for self or someone else
    calling_for_self = getattr(userdata, "customer_calling_for_self", True)
    
    if calling_for_self:
        confirmation_prompt = f"So your gender is {spoken_gender}, correct?"
    else:
        confirmation_prompt = f"So their gender is {spoken_gender}, correct?"
    
    await context.session.say(
        confirmation_prompt,
        allow_interruptions=True
    )
    
    return None


@function_tool()
async def on_gender_confirmed(context: RunContext_T):
    """Called when gender is confirmed."""
    logger.info("GenderCollector: on_gender_confirmed called")
    
    userdata = context.userdata
    userdata.gender_confirmed = True
    
    return await check_eligibility_and_route(context)


@function_tool()
async def on_gender_not_confirmed(context: RunContext_T):
    """Called when gender is not confirmed - route to SaveGenderCollector."""
    logger.info("GenderCollector: on_gender_not_confirmed - routing to SaveGenderCollector")
    
    userdata = context.userdata
    userdata.gender_confirmed = False
    
    return AgentRegistry.get_agent("savegendercollector")


@function_tool()
async def on_gender_not_given(context: RunContext_T):
    """Called when gender is not provided - route to SaveGenderCollector."""
    logger.info("GenderCollector: on_gender_not_given - routing to SaveGenderCollector")
    
    userdata = context.userdata
    
    return AgentRegistry.get_agent("savegendercollector")


@function_tool()
async def handle_unclear_response(context: RunContext_T):
    """Called when user provides unclear/unrelated response that can't be interpreted as gender."""
    logger.info("GenderCollector: Unclear response detected - routing to SaveGenderCollector")
    
    userdata = context.userdata
    userdata.customer_gender = None  # Don't store anything for unclear responses
    
    return AgentRegistry.get_agent("savegendercollector")


@function_tool()
async def handle_presence_acknowledgment(context: RunContext_T):
    """Called when user responds to 'Are you still there?' - repeats the last gender question."""
    userdata = context.userdata
    
    # Clear the silence check flag
    if hasattr(userdata, 'silence_check_asked'):
        userdata.silence_check_asked = False
        logger.info("GenderCollector: Clearing silence_check_asked flag and repeating last question")
    
    # Check if we have a gender to confirm
    gender = getattr(userdata, 'customer_gender', None)
    if gender:
        # We have gender stored, so we were waiting for confirmation
        await validate_gender(context)
    else:
        # No gender stored yet, repeat the initial question
        caller_for_other = getattr(userdata, "caller_for_other", False)
        if caller_for_other:
            await context.session.say(
                "May I know the gender of the person you're looking to insure?",
                allow_interruptions=True
            )
        else:
            await context.session.say(
                "May I know your gender?",
                allow_interruptions=True
            )
    
    return None


async def check_eligibility_and_route(context: RunContext_T):
    """Check eligibility and route to appropriate agent."""
    userdata = context.userdata
    
    # Calculate age if needed
    age = getattr(userdata, "customer_age", None)
    dob = getattr(userdata, "customer_date_of_birth", None)
    
    if age is None and dob:
        age = calculate_age_from_dob(dob)
        if age is not None:
            userdata.customer_age = age
    
    # Check age eligibility
    if age is None:
        userdata.customer_valid_age = None
    else:
        state = getattr(userdata, "customer_state", None)
        gender = getattr(userdata, "customer_gender", None)
        
        eligible = check_age_eligibility(
            state or "DEFAULT",
            age,
            gender if state and gender and gender in ["M", "F"] else None
        )
        
        userdata.customer_valid_age = eligible
    
    # Update overall eligibility
    logger.info("=" * 60)
    logger.info("ELIGIBILITY CHECK (GenderCollector):")
    logger.info(f"  customer_state: {getattr(userdata, 'customer_state', 'NOT SET')}")
    logger.info(f"  customer_state_valid: {getattr(userdata, 'customer_state_valid', 'NOT SET')}")
    logger.info(f"  customer_age: {getattr(userdata, 'customer_age', 'NOT SET')}")
    logger.info(f"  customer_valid_age: {getattr(userdata, 'customer_valid_age', 'NOT SET')}")
    logger.info(f"  customer_tcpa_consent: {getattr(userdata, 'customer_tcpa_consent', 'NOT SET')}")
    logger.info(f"  customer_gender: {getattr(userdata, 'customer_gender', 'NOT SET')}")
    logger.info("=" * 60)
    
    update_customer_eligible_flag(userdata)
    
    logger.info(f"FINAL customer_eligible result: {userdata.customer_eligible}")
    
    # Route based on eligibility
    if userdata.customer_eligible is True:
        logger.info("✅ ELIGIBLE → transferpermissionagent")
        return AgentRegistry.get_agent("transferpermissionagent")
    else:
        logger.info("❌ NOT eligible → addresscollector")
        return AgentRegistry.get_agent("addresscollector")


