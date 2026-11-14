"""Character identity, speech gating and reference request-history budgets."""

from copy import deepcopy
import hashlib

import pytest

from amika.conversation.prompts import (SURFACE_SYSTEM_PROMPT, WAIFU_SYSTEM_PROMPT,
    chat_messages, trim_conversation_history)


def test_current_full_persona_keeps_output_contract_and_excludes_commented_alternate():
    assert 'Return exactly one valid JSON object' in WAIFU_SYSTEM_PROMPT
    assert 'Prefer one natural spoken sentence per segment' in WAIFU_SYSTEM_PROMPT
    assert '1–3 short sentences' not in WAIFU_SYSTEM_PROMPT
    assert '24-year-old' not in SURFACE_SYSTEM_PROMPT
    assert hashlib.sha256(WAIFU_SYSTEM_PROMPT.encode()).hexdigest() == (
        '915bca33b147c0c505659a161999226faa0ff6c76a395190bf219ce5ac5efed2')
    assert hashlib.sha256(SURFACE_SYSTEM_PROMPT.encode()).hexdigest() == (
        '37e6a48c6986debcad86cbd7d6fd54998f806cddfde6dfb0bd34e1e121117e65')


def test_history_keeps_newest_eight_messages_in_original_order():
    history = [{'role': 'user' if index % 2 == 0 else 'assistant', 'content': str(index)} for index in range(16)]
    assert trim_conversation_history(history) == history[-8:]
    assert trim_conversation_history(None) == []


def test_history_uses_utf16_ceil_per_message_and_retains_oversized_newest():
    history = [{'role': 'user', 'content': 'a' * 4}, {'role': 'assistant', 'content': '👩' * 1399}]
    assert trim_conversation_history(history) == history[1:]  # 700 tokens + 1 exceeds the budget.
    history[-1]['content'] = 'a' * 10000
    assert trim_conversation_history(history) == history[1:]
    history[-1]['content'] = 'a' * 2796
    assert trim_conversation_history(history) == history


def test_history_filters_invalid_roles_and_serializes_reference_content():
    history = [{'role': 'system', 'content': 'bad'}, None,
        {'role': 'user', 'content': None}, {'role': 'assistant', 'content': {'a': 'é'}}]
    assert trim_conversation_history(history) == [{'role': 'user', 'content': '""'},
        {'role': 'assistant', 'content': '{"a":"é"}'}]


@pytest.mark.parametrize('available, selection, style', [(False, 'native', True),
    (True, 'native', True), (True, 'mapped', True), (True, 'native', False)])
def test_request_keeps_current_user_outside_history_budget_and_gates_speech_prompts(available, selection, style):
    messages = [{'role': 'user', 'content': 'old'}, {'role': 'assistant', 'content': 'reply'},
        {'role': 'user', 'content': 'current'}]
    captured = deepcopy(messages)
    result = chat_messages(messages, tts_available=available, tts_params={
        'expression': {'selection': selection}, 'speechStyle': {'enabled': style}})
    assert messages == captured and result[1:] == messages
    system = result[0]['content']
    assert system.startswith(WAIFU_SYSTEM_PROMPT)
    assert ('Speech emotion metadata:' in system) == (available and selection != 'mapped')
    assert ('Gaya bicara:' in system) == (available and style)
