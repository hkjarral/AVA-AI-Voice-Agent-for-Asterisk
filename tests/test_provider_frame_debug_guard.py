"""Exercise the real encoder without initializing telephony services."""
import ast
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from src.audio.resampler import resample_audio


def encoder(namespace):
    tree = ast.parse(Path('src/engine.py').read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and any(isinstance(m, ast.FunctionDef) and m.name == '_encode_for_provider' for m in n.body))
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '_encode_for_provider')
    method.decorator_list = []
    module = ast.Module(body=[method], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), '<encoder>', 'exec', flags=__import__('__future__').annotations.compiler_flag), namespace)
    return namespace['_encode_for_provider']


@pytest.mark.parametrize('rate', [8000, 16000])
def test_effective_level_changes_each_frame(rate):
    logger = Mock()
    ns = dict(__name__='src.engine', logging=logging, logger=logger, Tuple=tuple, resample_audio=resample_audio)
    encode = encoder(ns)
    engine = SimpleNamespace(_canonicalize_encoding=lambda s: s, _resample_state_provider_in={})
    provider = SimpleNamespace(config=SimpleNamespace(provider_input_encoding='pcm16', provider_input_sample_rate_hz=rate))
    effective = logging.getLogger('src.engine')
    old = effective.level
    try:
        outputs = []
        for level in (logging.INFO, logging.DEBUG, logging.WARNING, logging.DEBUG):
            effective.setLevel(level)
            logger.reset_mock()
            engine._resample_state_provider_in.clear()
            session = SimpleNamespace(call_id='correlation-test', resamplers=SimpleNamespace(provider_input={}))
            outputs.append(encode(engine, session, 'test', provider, b'\x00\x00'*160, 8000))
            assert logger.debug.call_count == (3 if rate == 16000 else 2) if level == logging.DEBUG else logger.debug.call_count == 0
            for event in logger.debug.call_args_list:
                assert event.kwargs['call_id'] == 'correlation-test'
                assert event.kwargs['provider'] == 'test'
        assert all(output == outputs[0] for output in outputs)
    finally:
        effective.setLevel(old)
