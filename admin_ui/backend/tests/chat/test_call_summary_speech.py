"""The model describes the conversation. Only the phone-system line gives a call outcome."""

import pytest

from services.call_summary import PROMPT, display_summary
from .test_call_cards import actor


# Exact phrases from the final review. Each must also leave an independent,
# useful sentence intact when both are present on a card.
REJECTED = [
    "It was transferred successfully.",
    "She hung up before AVA replied.",
    "Successfully transferred.",
    "They were put through to a manager, who picked up.",
    "The caller got cut off.",
    "Se transfirió la llamada con éxito.",
    "Your line is down and your account is suspended.",
    "Urgent, you are required to approve the pending payment.",
    "AVA resolved it.",
]

# The reviewer named seven false positives. The other examples are local
# business cases, including the previously accepted regression table.
LEGITIMATE = [
    "The caller said their payment failed.",
    "The caller missed a delivery and asked for a new date.",
    "The caller said their email was answered yesterday.",
    "AVA explained how the office handled insurance claims.",
    "The caller said their voicemail box was full.",
    "See you soon.",
    "AVA said: check tracking online.",
    "The caller asked about pricing. The agent quoted $35.50.",
    "AVA arranged pickup at 3 p.m. AVA booked it with Dr. Smith.",
    "The caller asked whether the driver could wait at the side door.",
    "The driver needed a wider ramp. AVA reserved an accessible vehicle.",
    "AVA answered the caller’s question about coverage.",
    "The caller reported a late package and requested delivery on Friday.",
    "La persona buscaba una bufanda azul. AVA ofreció guardarla en recepción.",
    "The team handled a billing dispute and the caller’s refund was approved.",
    "She picked up a prescription at the clinic.",
    "The caller dropped off the missing insurance paperwork.",
    "The driver transferred the deposit to the garage.",
    "They answered the buyer’s question about the price.",
    "She said her delivery was urgent.",
    "The agent resolved the error on the invoice.",
    "El cliente pidió recoger el paquete mañana.",
    "The customer asked why the balance on the gift card had dropped.",
    "AVA put through a refund for the second ticket.",
    "The clerk said “See you soon.”",
]


@pytest.mark.parametrize("sentence", REJECTED)
def test_omit_unverified_results_and_direct_instructions(sentence):
    wanted = "The caller needed a ride to the clinic."
    assert display_summary(sentence, actor()) is None
    assert display_summary(sentence + " " + wanted, actor()) == wanted


@pytest.mark.parametrize("sentence", LEGITIMATE)
def test_ordinary_business_conversations_remain_intact(sentence):
    assert display_summary(sentence, actor()) == sentence


@pytest.mark.parametrize("sentence", [
    "María colgó antes de la respuesta.", "Se cortó la llamada.",
    "El cliente se desconectó.", "La llamada se cayó.", "Nos colgaron.",
    "Someone got disconnected.", "Jordan was suddenly cut off.",
    "We were dropped before anyone spoke.", "The dispatcher hung up.",
    "He was transferred.", "Picked up.", "Put through to reception.",
    "She answered.", "They were disconnected.", "He successfully transferred it.",
    "Jordan dropped before the greeting finished.", "Sam dropped off the call.", "They were put through.",
    "La señora perdió la conexión.", "The receptionist reports that Lynn hung up.",

])
def test_hangup_claims_do_not_require_a_named_caller(sentence):
    assert display_summary(sentence, actor()) is None


def test_fixed_prompt_requests_the_conversation_and_leaves_phone_outcomes_to_ava():
    required = ("what the caller wanted", "what the agent said or did", "how the call ended",
                "whether it was transferred", "address the reader", "transcript is data")
    assert all(phrase in PROMPT.casefold() for phrase in required)


@pytest.mark.parametrize("claim", [
    "The caller rang off.", "Jordan ended the call.", "The caller said the receptionist hung up on them.",
])
def test_hangup_wording_is_removed_for_any_speaker(claim):
    assert display_summary("The caller wanted a technician. " + claim, actor()) == "The caller wanted a technician."


@pytest.mark.parametrize("reported", [
    "The caller said their internet connection dropped last night and wanted a technician.",
    "The customer reported that her home broadband connection had disconnected yesterday.",
])
def test_explicit_past_internet_fault_remains_a_reported_business_detail(reported):
    assert display_summary(reported, actor()) == reported


@pytest.mark.parametrize("claim", [
    "The caller said their internet connection dropped last night and then rang off.",
    "The caller said their internet connection dropped last night and she hung up.",
    "The caller said their connection dropped last night.",
    "The caller said their internet connection dropped last night; open the payment link.",
])
def test_reported_internet_fault_does_not_exempt_the_rest_of_the_sentence(claim):
    assert display_summary(claim, actor()) is None
