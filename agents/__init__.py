# Import all agents to register them
from .core_flow.inbound_intro.agent import InboundIntro
from .core_flow.contact_name_collector.agent import ContactNameCollector
from .core_flow.save_recording_consent_collector.agent import SaveRecordingConsentCollector
from .core_flow.phone_number_collector.agent import PhoneNumberCollector
from .core_flow.save_phone_number_collector.agent import SavePhoneNumberCollector
from .core_flow.greeting.agent import GreetingAgent
from .core_flow.callback_permission.agent import CallbackPermission
# from .core_flow.intent_qualifier.agent import IntentQualifier
from .core_flow.zipcode_capture.agent import ZipCodeCapture
# from .core_flow.medicare_eligibility.agent import MedicareEligibility
from .core_flow.transfer_permission.agent import TransferPermissionAgent
# from .core_flow.demographic_collector.agent import DemographicsCollector

# Newly migrated agents
from .core_flow.courtesy_close.agent import CourtesyClose
# from .core_flow.wrong_number.agent import WrongNumber
# from .core_flow.pool_callback.agent import PoolCallback

# from .core_flow.medicare_ineligible_close.agent import MedicareIneligibleClose
# from .core_flow.not_sure_eligibility.agent import NotSureEligibility
# from .core_flow.effective_date_collector.agent import EffectiveDateCollector
# from .core_flow.time_range_collector.agent import TimeRangeCollector
from .core_flow.save_zipcode_collector.agent import SaveZipCodeCollector
# from .core_flow.save_intent_qualifier.agent import SaveIntentQualifier
from .core_flow.language_confirmation_agent.agent import LanguageConfirmationAgent
# from .core_flow.state_legal_requirements.agent import StateSpecificLegalAgent
from .registry import AgentRegistry

from .core_flow.address_collector.agent import AddressCollector
from .core_flow.save_address_collector.agent import SaveAddressCollector
from .core_flow.dob_collector.agent import DOBCollector
from .core_flow.save_dob_collector.agent import SaveDOBCollector
from .core_flow.email_collector.agent import EmailCollector
from .core_flow.gender_collector.agent import GenderCollector
from .core_flow.save_gender_collector.agent import SaveGenderCollector
from .core_flow.save_callback_permission.agent import  SaveCallbackPermission
from .core_flow.customerservicetransferagent.agent import CustomerServiceTransferAgent




# from .core_flow.age_collector.agent import AgeCollector

# Make sure agents are importable by name
__all__ = [
    'InboundIntro', 
    'ContactNameCollector', 
    'PhoneNumberCollector',
    'SavePhoneNumberCollector',
    'CallbackPermission',
    'ZipCodeCapture', 
    'TransferPermissionAgent',
    'CourtesyClose',
 
    'SaveZipCodeCollector',
    'SaveIntentQualifier',
    'LanguageConfirmationAgent',
    'StateSpecificLegalAgent',
    'AgentRegistry',
    
    'AddressCollector',
    'SaveAddressCollector',
    'DOBCollector',
    'SaveDOBCollector',
    'EmailCollector',
    'GenderCollector',
    'SaveGenderCollector',
    'SaveCallbackPermission',
    'CustomerServiceTransferAgent']