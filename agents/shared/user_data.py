import json
from dataclasses import dataclass, field
from typing import Optional
from livekit.agents.voice import Agent

@dataclass
class UserData:
    customer_first_name: Optional[str] = None
    customer_last_name: Optional[str] = None
    customer_phone: Optional[str] = None
    customer_transcript_phone: Optional[str] = None
    customer_intent_savecall_flow: Optional[bool] = None

    customer_ani: Optional[str] = None
    customer_zip: Optional[str] = None
    customer_update_zipcode: Optional[str] = None

    customer_state: Optional[str] = None
    customer_state_valid: Optional[bool] = None
    customer_recording_consent: Optional[bool] = None
    customer_tcpa_consent: Optional[bool] = None
    customer_valid_age: Optional[bool] = None
    customer_intent: Optional[bool] = None
    client_tfn: Optional[str] = None
    client_campaign: Optional[str] = None

    customer_update_name_flow: Optional[bool] = None
    customer_update_phone_number: Optional[bool] = None

    need_choice: Optional[str] = None
    customer_recording_revocation_flow: Optional[bool] = None
    
    agents: dict[str, Agent] = field(default_factory=dict)
    prev_agent: Optional[Agent] = None
    transfer_attempted: Optional[bool] = False
    transfer_successful: Optional[bool] = False
    business_hours: Optional[bool] = None
    genesys_conversation_id: Optional[str] = None
    afid: Optional[str] = None
    call_date: Optional[str] = None
    customer_soa_consent: Optional[bool] = None   
    customer_medicare_eligibility: Optional[bool] = None
    customer_phone_number: Optional[bool] = None
    call_ending_reason: Optional[str] = None 
    caller_is_self: bool = True  # Default to True
    caller_for_other: bool = False
    customer_date_of_birth: Optional[str] = None  # Format: YYYY-MM-DD
    customer_gender: Optional[str] = None  # M/F/U
    customer_street_address: Optional[str] = None
    customer_city: Optional[str] = None
    customer_email: Optional[str] = None
    invoca_call_id: Optional[str] = None  # From SIP headers
    environment: Optional[str] = None  # From SIP headers (PROD/QA/etc)
    call_ending_reason: Optional[str] = None
    call_end_stage: Optional[str] = None
    transfer_customer_service: Optional[bool] = False
    language: Optional[str] = None  # english / spanish

    
    # Calculated fields (helper properties)
    
    def summarize(self) -> str:
            """Updated summarize method to include all new fields"""
            data = {
                # Customer Identity
                "customer_first_name": self.customer_first_name or "unknown",
                "customer_last_name": self.customer_last_name or "unknown",
                "customer_phone": self.customer_phone or "unknown",
                "customer_transcript_phone": self.customer_transcript_phone or "unknown",
                "customer_ani": self.customer_ani or "unknown",
                
                # Customer Location
                "customer_zip": self.customer_zip or "unknown",
                "customer_state": self.customer_state or "unknown",
                "customer_street_address": self.customer_street_address or "unknown",
                "customer_city": self.customer_city or "unknown",
                
                # Customer Details - NEW FIELDS
                "customer_date_of_birth": self.customer_date_of_birth or "unknown",
                "customer_gender": self.customer_gender,
                "customer_email": self.customer_email or "unknown",
                
                # Validation Flags
                "customer_state_valid": self.customer_state_valid if self.customer_state_valid is not None else None,
                "customer_valid_age": self.customer_valid_age if self.customer_valid_age is not None else None,
                "customer_eligible": self.customer_eligible,  # Calculated field
                
                # Consent Flags
                "customer_recording_consent": self.customer_recording_consent or False,
                "customer_tcpa_consent": self.customer_tcpa_consent if self.customer_tcpa_consent is not None else None,
                "customer_soa_consent": self.customer_soa_consent or False,
                "customer_medicare_eligibility": self.customer_medicare_eligibility or False,
                
                # Customer Intent
                "customer_intent": self.customer_intent or False,
                
                # Campaign Tracking
                "client_tfn": self.client_tfn or "unknown",
                "client_campaign": self.client_campaign or "unknown",
                "genesys_conversation_id": self.genesys_conversation_id or "unknown",
                "invoca_call_id": self.invoca_call_id or "unknown",  # NEW
                "afid": self.afid or "unknown",
                "environment": self.environment or "unknown",  # NEW
                
                # Call Metadata
                "call_date": self.call_date or "unknown",
                "call_ending_reason": self.call_ending_reason or "unknown",  # NEW
                "call_end_stage": self.call_end_stage or "unknown",  # NEW
                
                # Transfer Status
                "transfer_attempted": self.transfer_attempted or False,
                "transfer_successful": self.transfer_successful or False,
                "transfer_customer_service": self.transfer_customer_service or False,  # NEW
                "business_hours": self.business_hours if self.business_hours is not None else False,
            }
            
            return json.dumps(data)
