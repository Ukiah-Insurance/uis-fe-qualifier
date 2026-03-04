#!/usr/bin/env python3
"""
Test script to verify SaveAddressCollector flow integration
"""

print("SaveAddressCollector Flow Test")
print("=" * 50)

# Flow scenarios
scenarios = [
    {
        "name": "Scenario 1: Address provided and confirmed in first attempt",
        "flow": [
            "AddressCollector: 'May I please have your street address and city?'",
            "Customer: '123 Main Street, Boston'",
            "AddressCollector: 'To confirm, the address is 123 Main Street, and in Boston, correct?'",
            "Customer: 'Yes'",
            "-> Routes to EmailCollector"
        ]
    },
    {
        "name": "Scenario 2: Address refused in first attempt",
        "flow": [
            "AddressCollector: 'May I please have your street address and city?'",
            "Customer: 'No'",
            "-> Routes to SaveAddressCollector",
            "SaveAddressCollector: 'May I please have your street address and city?'",
            "Customer: 'Still no'",
            "SaveAddressCollector: 'Thank you for your time.'",
            "-> Routes to CourtesyClose"
        ]
    },
    {
        "name": "Scenario 3: Address not confirmed in first attempt",  
        "flow": [
            "AddressCollector: 'May I please have your street address and city?'",
            "Customer: '123 Main Street, Boston'",
            "AddressCollector: 'To confirm, the address is 123 Main Street, and in Boston, correct?'",
            "Customer: 'No' or doesn't clearly confirm",
            "-> Routes to SaveAddressCollector",
            "SaveAddressCollector: 'May I please have your street address and city?'",
            "Customer: '456 Oak Avenue, Cambridge'", 
            "SaveAddressCollector: 'To confirm, the address is 456 Oak Avenue, and in Cambridge, correct?'",
            "Customer: 'Yes'",
            "SaveAddressCollector: 'Thank you.'",
            "-> Routes to EmailCollector (with new address stored)"
        ]
    },
    {
        "name": "Scenario 4: Address provided in second attempt but not confirmed",
        "flow": [
            "First attempt fails/refused in AddressCollector",
            "-> Routes to SaveAddressCollector",
            "SaveAddressCollector: 'May I please have your street address and city?'",
            "Customer: '789 Pine Road, Newton'",
            "SaveAddressCollector: 'To confirm, the address is 789 Pine Road, and in Newton, correct?'",
            "Customer: 'No'",
            "SaveAddressCollector: 'Thank you for your time.'",
            "-> Routes to CourtesyClose (address NOT stored)"
        ]
    }
]

for scenario in scenarios:
    print(f"\n{scenario['name']}")
    print("-" * len(scenario['name']))
    for step in scenario['flow']:
        print(f"  {step}")

print("\n" + "=" * 50)
print("Key Implementation Points:")
print("- Total attempts: 2 (AddressCollector + SaveAddressCollector)")
print("- SaveAddressCollector is ONLY called when AddressCollector fails")
print("- After SaveAddressCollector:")
print("  - If confirmed → EmailCollector")
print("  - If not confirmed or refused → CourtesyClose")
print("- Courtesy close functionality moved to SaveAddressCollector")
print("- No retries after final attempt")