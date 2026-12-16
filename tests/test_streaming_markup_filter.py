import pytest
from src.tools.parser import StreamingMarkupFilter, StreamingSentenceBuffer, extract_text_without_tools


def run(chunks):
    f = StreamingMarkupFilter()
    return "".join(f.feed(c) for c in chunks) + f.flush()


CALL = '<tool_call>\n{"name": "hangup_call", "arguments": {"farewell_message": "Bye. Take care."}}\n</tool_call>'


def test_plain_text_passes_through_unchanged_and_immediately():
    f = StreamingMarkupFilter()
    assert f.feed("Sure, one moment. ") == "Sure, one moment. "
    assert f.feed("I'll put you through.") == "I'll put you through."


def test_whole_tool_call_block_is_dropped():
    assert run([CALL]) == ""


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 11])
def test_tool_call_split_across_chunks_is_dropped(size):
    chunks = [CALL[i:i + size] for i in range(0, len(CALL), size)]
    assert run(chunks) == ""


@pytest.mark.parametrize("size", [1, 4, 9])
def test_spoken_text_before_split_tool_call_is_kept(size):
    text = "Sure, one moment. " + CALL
    assert run([text[i:i + size] for i in range(0, len(text), size)]) == "Sure, one moment. "


def test_tag_split_exactly_at_the_underscore():
    assert run(["Okay. <tool", "_call>{\"name\":\"x\"}</tool", "_call> Done."]) == "Okay.  Done."


def test_think_block_is_dropped_even_when_split():
    assert run(["<thi", "nk>the caller wants ", "sales</th", "ink>Putting you through."]) == "Putting you through."


def test_unclosed_block_at_end_is_never_spoken():
    assert run(["Goodbye. <tool_call>{\"name\": \"hangup_call\""]) == "Goodbye. "


def test_stray_closing_tag_is_removed():
    assert run(["</tool_call>Hello."]) == "Hello."


def test_other_angle_brackets_are_spoken():
    assert run(["Press 1 if 3 < 4 and <b>bold</b> stays."]) == "Press 1 if 3 < 4 and <b>bold</b> stays."
    f = StreamingMarkupFilter()
    assert f.feed("a <") == "a "          # could be a tag: held
    assert f.feed("3 b") == "<3 b"        # not a tag: released with the next chunk


def test_case_insensitive_tags():
    assert run(["<TOOL_CALL>{}</Tool_Call>ok"]) == "ok"


def test_non_ascii_text_keeps_indexes_aligned():
    assert run(["İstanbul <b>x</b> ok"]) == "İstanbul <b>x</b> ok"
    assert run(["<think>abİ</think>Hello."]) == "Hello."
    assert run(["İ<think>x</think>Hello."]) == "İHello."


@pytest.mark.parametrize("size", [1, 3, 8])
def test_tool_call_without_closing_tag_keeps_the_speech_after_its_json(size):
    text = '<tool_call>{"name": "x", "arguments": {"note": "a } and < inside"}} Let me check that for you.'
    assert run([text[i:i + size] for i in range(0, len(text), size)]) == " Let me check that for you."


def test_incomplete_tool_json_at_end_is_dropped():
    assert run(['Sure. <tool_call>{"name": "x", "arguments": {"a": "b"']) == "Sure. "


def test_lone_angle_bracket_at_end_is_spoken():
    assert run(["Price is 3 <"]) == "Price is 3 <"
    assert run(["Wait <too"]) == "Wait "


def all_two_chunk_splits(text):
    return [[text[:i], text[i:]] for i in range(len(text) + 1)]


XML_CALL = ('A<tool_call>\n<function=save_message>\n<parameter=details>\n{"room": "x", "n": 2}\n'
            '</parameter>\n</function>\n</tool_call>B')


@pytest.mark.parametrize("text", [
    XML_CALL,
    'A<tool_call>[{"name":"x"}, {"name":"y"}]</tool_call>B',
    'A<tool_call>[{"note":"</tool_call>LEAK"}]</tool_call>B',  # array body: closing tag inside a string
    'A<tool_call> [ {"note":"</tool_call>LEAK"}]</tool_call>B',
    'A<tool_call>[note] x</tool_call>B',  # not JSON: ends at the closing tag
    'A<tool_call>{"name":"x","arguments":{}}}\n</tool_call>B',
    'A<tool_call>{"name":"x"}\n{"name":"y"}</tool_call>B',
    'A<tool_call>{"a": "x </tool_call> y"}</tool_call>B',
    'A<tool_call>{"name":"x"}, {"name":"y"}</tool_call>B',  # comma between two calls
    'A<tool_call>{"name":"x"}, "arguments": {"a": 1}}</tool_call>B',  # quote after a comma is JSON
])
def test_result_does_not_depend_on_where_chunks_split(text):
    for chunks in all_two_chunk_splits(text):
        assert run(chunks) == "AB", chunks


@pytest.mark.parametrize("text", [
    'A<tool_call>{"name":"x"</tool_call>B',  # malformed JSON, explicit closing tag
    'A<tool_call>{} {"note":"</tool_call>LEAK"}</tool_call>B',  # closing tag inside a later object's string
])
def test_closing_tag_is_found_outside_json_strings_only(text):
    for chunks in all_two_chunk_splits(text):
        assert run(chunks) == "AB", chunks


def test_comma_after_a_complete_tool_json_goes_with_the_call():
    text = 'A<tool_call>{"name":"x"}, okay.'
    for chunks in all_two_chunk_splits(text):
        assert run(chunks) == "A okay.", chunks


def test_unclosed_string_with_a_closing_tag_inside_stays_silent():
    # The body never closed: the "</tool_call>" sits inside a cut-off string, so nothing after it is speech.
    text = 'Before. <tool_call>{"note":"</tool_call>private tool text'
    for chunks in all_two_chunk_splits(text):
        assert run(chunks) == "Before. ", chunks


def test_unescaped_quote_in_tool_json_does_not_silence_the_reply():
    text = 'A<tool_call>{"q":"5\'11" tall"}</tool_call> Done.'
    for chunks in all_two_chunk_splits(text):
        assert run(chunks) == "A Done.", chunks


def test_long_tool_call_fed_one_char_at_a_time_is_linear():
    import time
    text = '<tool_call>{"note": "' + "x" * 8000 + '"}</tool_call>Ok.'
    f = StreamingMarkupFilter()
    start = time.perf_counter()
    out = "".join(f.feed(ch) for ch in text) + f.flush()
    assert out == "Ok."
    assert time.perf_counter() - start < 2.0


@pytest.mark.parametrize("speech", ['"Your appointment is booked."', '"Okay.', ' "Hi," she said.'])
def test_quoted_speech_after_a_complete_tool_json_is_kept(speech):
    text = '<tool_call>{"name":"x"} ' + speech
    for chunks in all_two_chunk_splits(text):
        assert run(chunks) == " " + speech, chunks


TOOLS = ("hangup_call", "blind_transfer", "end_call")


@pytest.mark.parametrize("text", [
    "Use the {name} placeholder.",
    "Use the {} placeholder.",
    'Say {"a": 1} now.',
    'Price {"usd": 5} today.',
    "I love *pizza* {really}",
    "Press *star* {",
    "Say *the* {name} placeholder.",
    'Value {"name": "x"} here.',  # a "name" alone is not a call unless it names a known tool
])
def test_strict_bare_keeps_ordinary_braces(text):
    assert extract_text_without_tools(text, strict_bare=True, tool_names=TOOLS) == text


@pytest.mark.parametrize("text, expected", [
    ('Okay. hangup_call {"farewell_message": "Bye."} Bye.', "Okay.  Bye."),  # known tool by the word before it
    ('Okay. END_CALL {"reason": "done"}', "Okay."),  # case-insensitive
    ('Okay. call {"name": "blind_transfer", "target": "sales"}', "Okay."),  # known tool by "name"
    ('Okay. foo {"name": "x", "arguments": {}} Bye.', "Okay.  Bye."),  # call shape, unknown tool
    ('Okay. foo {"name": "x", "parameters": {}}', "Okay."),
    ('Use the {name} field. *hangup_call* {"farewell_message": "Bye."}', "Use the {name} field."),
])
def test_strict_bare_still_strips_real_calls(text, expected):
    assert extract_text_without_tools(text, strict_bare=True, tool_names=TOOLS) == expected


@pytest.mark.parametrize("example", ["hangup_call {}", "*hangup_call* {}"])
@pytest.mark.parametrize("prefix", ["Say ", ""])
def test_quoted_call_example_survives_but_following_call_is_removed(example, prefix):
    ordinary = prefix + '{"example": "' + example + '"} now.'
    for actual in ("hangup_call {}", "*hangup_call* {}"):
        text = ordinary + " " + actual
        assert extract_text_without_tools(text, strict_bare=True, tool_names=TOOLS) == ordinary


def test_sentence_boundaries_across_escaped_quotes_and_nested_objects():
    first = r'Use {"a": {"b": "say \"}. Keep this.\""}} here!'
    for chunks in all_two_chunk_splits(first + " Next? Last"):
        buf = StreamingSentenceBuffer()
        assert [s.strip() for c in chunks for s in buf.feed(c)] == [first, "Next?"]
        assert buf.flush() == "Last"


def test_default_mode_keeps_the_old_best_effort_stripping():
    # Non-streaming callers keep the old behaviour.
    assert extract_text_without_tools("Use the {name} placeholder.") == "Use  placeholder."
    assert extract_text_without_tools("I love *pizza* {really}") == "I love"
