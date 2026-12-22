import pytest
from src.tools.telephony.hangup_policy import text_is_explicit_question

@pytest.mark.parametrize('text', ['How do I book', 'Could you help', 'Hello, what services do you offer', 'هل يمكنك مساعدتي؟', '営業時間は？'])
def test_explicit_questions_without_english_punctuation(text):
    assert text_is_explicit_question(text)

@pytest.mark.parametrize('text', ['', 'Thank you goodbye', 'I have what I need', 'Please end the call', 'Gracias adiós'])
def test_statements_and_closings_are_not_questions(text):
    assert not text_is_explicit_question(text)
