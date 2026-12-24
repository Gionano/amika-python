"""Native surface/deep reply coordination; no playback or memory ownership."""

import asyncio
from collections.abc import Mapping
from contextlib import aclosing
import inspect
import json

from amika.core.messages import freeze
from amika.providers import ProviderError
from amika.vision.visual_context import normalize_visual_context
from .prompts import WAIFU_SYSTEM_PROMPT, reply_messages, resolve_personality_prompts
from .reply_parser import normalize_register, take_sentence, utf16_clip
from .reply_stream import ReplyStream
from .reply_text import resolve_tts_params


class StageError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__('Conversation stage could not complete.')


class StageCleanupError(StageError):
    def __init__(self, owner):
        self.owner = owner
        super().__init__('CLEANUP')


def check_cancel(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise ProviderError('ABORTED')


def deep_guidance(value):
    if type(value) is str:
        return {'hint': utf16_clip(value, 1600)}
    if not isinstance(value, Mapping):
        return {}
    result = {}
    if type(value.get('hint')) is str:
        result['hint'] = utf16_clip(value['hint'], 1600)
    plan = value.get('plan')
    if type(plan) is str:
        result['plan'] = utf16_clip(plan, 2400)
    elif isinstance(plan, (list, tuple)):
        result['plan'] = [utf16_clip(item, 300) for item in plan if type(item) is str][:8]
    return result


async def stage_events(registry, history, user_message, cancel_event, options, *, role,
                       system_prompt=WAIFU_SYSTEM_PROMPT, instruction=None,
                       max_tokens=None, continuation_text=None, strict_cleanup=False, vision=None, memory=None):
    vision = normalize_visual_context(vision)
    provider = registry.get(role)
    if provider is None:
        raise ProviderError(registry.status(role).get('code') or 'UNCONFIGURED')
    parser = ReplyStream(**options, continuation_text=continuation_text)
    request = {'messages': reply_messages(history, user_message, **options,
        system_prompt=system_prompt, internal_instruction=instruction, vision=vision, memory=memory),
        'json': True, 'cancel_event': cancel_event}
    if strict_cleanup:
        request['_nativeCleanup'] = True
    if max_tokens is not None:
        request['maxTokens'] = max_tokens
    iterator = None
    done = False
    try:
        check_cancel(cancel_event)
        iterator = provider.stream(request).__aiter__()
        async for event in iterator:
            check_cancel(cancel_event)
            if not isinstance(event, Mapping) or event.get('type') not in ('text', 'usage', 'done') or done:
                raise ProviderError('BAD_RESPONSE')
            if event['type'] == 'text':
                for parsed in parser.push(event.get('delta')):
                    check_cancel(cancel_event)
                    yield parsed
            elif event['type'] == 'done':
                done = True
        check_cancel(cancel_event)
        if not done:
            raise ProviderError('BAD_RESPONSE')
        for parsed in parser.finish():
            check_cancel(cancel_event)
            yield parsed
    finally:
        if iterator is not None:
            try:
                await iterator.aclose()
            except (Exception, asyncio.CancelledError):
                raise StageCleanupError(iterator) from None


async def generate_conversation(history, user_message, *, registry, cancel_event=None,
                                part_id_prefix='', skip_surface=False, guidance=None,
                                internal_instruction=None, on_deep_start=None, strict_cleanup=False, vision=None,
                                memory=None):
    """Emit bounded immutable parts in one turn; never fabricate playback evidence."""
    check_cancel(cancel_event)
    vision = normalize_visual_context(vision)
    raw_options = registry.reply_options() if hasattr(registry, 'reply_options') else {}
    surface_prompt, deep_prompt = resolve_personality_prompts(raw_options.get('personality'))
    options = {key: raw_options[key] for key in ('tts_available', 'tts_params') if key in raw_options}
    params = resolve_tts_params(options.get('tts_params'))
    state = {'full': '', 'emotion': 'netral', 'has_sentence': False, 'last_pause': 0,
        'surface_text': '', 'surface_mode': None, 'surface_status': 'ok', 'reflection': None}

    async def run_stage(stage, **kwargs):
        part_id = part_id_prefix + stage
        text, started, sentence_index, closed, first_delta = '', False, 0, False, True
        suppressed, emotion, pending, pending_bytes = False, state['emotion'], [], 0

        def publish(event):
            nonlocal text, started, sentence_index, closed, first_delta, emotion
            output = []
            if event['type'] == 'emotion':
                emotion = event['emotion']
                if not closed:
                    output.append({**event, 'stage': stage, 'partId': part_id})
            elif event['type'] == 'delta' and not closed and event['text']:
                delta = event['text']
                if stage == 'surface' and (first := take_sentence(text + delta)) is not None:
                    delta = (text + delta)[len(text):len(first[0])]
                if not delta:
                    return []
                spacer = ' ' if (first_delta and state['full'] and not state['full'][-1].isspace()
                    and not delta[0].isspace()) else ''
                if len((state['full'] + spacer + delta).encode('utf-8')) > 65536:
                    raise StageError('BAD_RESPONSE')
                if not started:
                    started = True
                    output.append({'type': 'reply_part', 'stage': stage, 'partId': part_id, 'status': 'start', 'text': ''})
                text += delta
                output.append({'type': 'reply_part', 'stage': stage, 'partId': part_id, 'status': 'delta', 'text': delta})
                first_delta = False
                state['full'] += spacer + delta
                output.append({**event, 'text': spacer + delta, 'stage': stage, 'partId': part_id})
            elif event['type'] == 'sentence' and not closed:
                sentence_text = event['text']
                if stage == 'surface':
                    first = take_sentence(sentence_text + ' ')
                    sentence_text = first[0] if first is not None else sentence_text
                pause_after = event.get('pauseAfterMs', params['expression']['sentencePauseMs'])
                phase_gap = max(0, params['expression']['segmentPauseMs'] - state['last_pause']) if (
                    sentence_index == 0 and state['has_sentence']) else 0
                sentence = {**event, 'text': sentence_text, 'stage': stage, 'partId': part_id,
                    'emotion': event.get('emotion', emotion), 'register': normalize_register(event.get('register')),
                    'segmentId': f"{part_id}:{event.get('segmentId', sentence_index)}",
                    'pauseBeforeMs': max(event.get('pauseBeforeMs', 0), phase_gap), 'pauseAfterMs': pause_after}
                sentence_index += 1
                state['has_sentence'], state['last_pause'], state['emotion'] = True, pause_after, sentence['emotion']
                closed = stage == 'surface'
                output.append(sentence)
            return output

        failure = None
        stage_memory = memory.get(stage) if isinstance(memory, Mapping) else None
        stream = stage_events(registry, history, user_message, cancel_event, options,
            vision=vision, memory=stage_memory, **kwargs)
        try:
            async for event in stream:
                check_cancel(cancel_event)
                if event['type'] == 'reply_metadata':
                    if stage == 'surface':
                        state['surface_mode'] = event.get('mode', state['surface_mode'])
                        state['surface_status'] = event.get('status', state['surface_status'])
                        if state['surface_mode']:
                            for buffered in pending:
                                for published in publish(buffered):
                                    yield freeze(published)
                            pending.clear()
                    elif event.get('reflectionRequest'):
                        state['reflection'] = event['reflectionRequest']
                    continue
                if event['type'] == 'opening_suppressed':
                    suppressed = True
                    continue
                if event['type'] == 'generation_progress':
                    yield freeze({**event, 'stage': stage, 'partId': part_id})
                    continue
                if stage == 'surface' and not state['surface_mode']:
                    pending_bytes += len(json.dumps(dict(event), ensure_ascii=False).encode('utf-8'))
                    if len(pending) >= 1024 or pending_bytes > 262144:
                        raise StageError('INVALID_SURFACE')
                    pending.append(event)
                else:
                    for published in publish(event):
                        yield freeze(published)
            if stage == 'surface' and not state['surface_mode']:
                raise StageError('INVALID_SURFACE')
            if stage == 'deep' and not text.strip() and not (suppressed and state['surface_text']):
                raise StageError('EMPTY_REPLY')
        except StageCleanupError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as error:
            check_cancel(cancel_event)
            if getattr(error, 'code', None) == 'ABORTED':
                raise ProviderError('ABORTED') from None
            failure = error.code if isinstance(error, (StageError, ProviderError)) else 'INTERNAL'
        finally:
            await stream.aclose()
        if stage == 'surface':
            state['surface_text'] = text.strip()
        if started:
            yield freeze({'type': 'reply_part', 'stage': stage, 'partId': part_id, 'status': 'done',
                'text': text.strip(), **({'partial': True} if failure else {})})
        if failure:
            raise StageError(failure)

    if not skip_surface and user_message is not None and registry.get('surface') is not None:
        try:
            async with aclosing(run_stage('surface', role='surface', max_tokens=256,
                    system_prompt=surface_prompt, instruction=SURFACE_PROMPT,
                    strict_cleanup=strict_cleanup)) as stream:
                async for event in stream:
                    yield event
        except StageCleanupError:
            raise
        except StageError as error:
            check_cancel(cancel_event)
            state['surface_mode'] = None
            yield freeze({'type': 'stage_error', 'stage': 'surface', 'code': error.code})
    if state['surface_mode'] != 'say' or not state['surface_text'] and state['surface_status'] == 'ok':
        check_cancel(cancel_event)
        if on_deep_start is not None:
            result = on_deep_start()
            if inspect.isawaitable(result):
                await result
        selected = guidance() if callable(guidance) else guidance
        if inspect.isawaitable(selected):
            selected = await selected
        check_cancel(cancel_event)
        context = json.dumps({'surfaceReply': state['surface_text'], 'guidance': deep_guidance(selected)},
            ensure_ascii=False, separators=(',', ':'))
        instruction = '\n\n'.join([DEEP_PROMPT,
            'Already-spoken reaction and private direction (context): ' + context,
            *([internal_instruction] if type(internal_instruction) is str and internal_instruction else [])])
        try:
            async with aclosing(run_stage('deep', role='llm', system_prompt=deep_prompt, instruction=instruction,
                    continuation_text=state['surface_text'], strict_cleanup=strict_cleanup)) as stream:
                async for event in stream:
                    yield event
        except StageCleanupError:
            raise
        except StageError as error:
            check_cancel(cancel_event)
            if not state['surface_text']:
                raise
            yield freeze({'type': 'stage_error', 'stage': 'deep', 'code': error.code})
    check_cancel(cancel_event)
    yield freeze({'type': 'conversation_done', 'text': state['full'].strip(), 'emotion': state['emotion'],
        **({'silent': True} if not state['full'].strip() else {}),
        **({'reflectionRequest': state['reflection']} if state['reflection'] else {})})

SURFACE_PROMPT = 'This is the surface stage: a quick, natural first reaction, not the substantive answer.\nChoose mode before writing speech:\n- say: only a greeting, acknowledgement, very brief agreement, or reflexive joke that needs no explanation, memory, real opinion, or meaningful emotional development.\n- say+think: briefly acknowledge the actual point, then let the deeper stage answer. Do not close the topic or throw the user\'s question back at them.\n- think: let the deeper stage answer directly. An optional short thinking filler is allowed when natural; it is not required.\nMost substantive conversation belongs to say+think or think. Your reaction must be at most one short natural sentence. No stock \'let me think\' in every reply.\nUse the current conversation language. Do not invent facts, actions, or an answer you have not considered.\nReturn only one JSON object in this exact member order: {"status":"ok","mode":"say+think","segments":[{"register":"casual","emotion":"netral","speechEmotion":"calm","text":"one short spoken reaction"}]}.\nstatus is ok, unfinished, or not-for-me. Empty segments are allowed when quietly waiting or thinking. Keep the existing avatar emotion and supported Fish vocabulary; omit speechEmotion when mapped speech mode is requested.\nDo not output private analysis, reflection instructions, or stage directions. Put all metadata before text.'

DEEP_PROMPT = "This is the deeper spoken stage. Respond to the actual conversation with a considered, natural answer.\nThe surface reaction in the following context is completed assistant speech in this same turn. The user message is its original trigger, not a new message after that reaction.\nReturn only the remaining new continuation. Never include that reaction again in segments, greet again, or paraphrase it as another opening.\nFor example, after 'Halo, sayang.' start directly with the new thought, not 'Halo juga, sayang.' After 'Ya gitu doang?' continue with the next thought instead of repeating that question.\nDo not invent a new user message or imply the user answered during the pause. The private guidance is conversation direction, never user memory.\nUse one natural spoken sentence per segment where possible. Vary tone with meaning, without forcing changes.\nIf useful guidance is needed after this reply finishes, append reflectionRequest as a concise practical goal, at most 500 characters. Do not write an inner monologue or private analysis."

