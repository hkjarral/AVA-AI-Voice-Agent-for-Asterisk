"""Isolated encoder CPU benchmark with real structlog processing, no services."""
import ast
import logging
import pathlib
import statistics
import time
from types import SimpleNamespace
import structlog
from src.audio.resampler import resample_audio
from src.logging_config import configure_logging

configure_logging()
root = logging.getLogger()
root.handlers.clear()
root.addHandler(logging.NullHandler())
tree = ast.parse(pathlib.Path('src/engine.py').read_text())
method = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == '_encode_for_provider')
method.decorator_list = []

class RemoveGuards(ast.NodeTransformer):
    def visit_If(self, node):
        if 'isEnabledFor' in ast.unparse(node.test):
            return node.body
        return self.generic_visit(node)

def build(candidate):
    import copy
    node = copy.deepcopy(method)
    if not candidate:
        node = RemoveGuards().visit(node)
    namespace = dict(__name__='src.engine', logging=logging, logger=structlog.get_logger('src.engine'), resample_audio=resample_audio)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), '<encoder>', 'exec', flags=__import__('__future__').annotations.compiler_flag), namespace)
    return namespace['_encode_for_provider']

for level in (logging.INFO, logging.DEBUG):
    root.setLevel(level)
    for rate in (8000, 16000):
        results = {False: [], True: []}
        for pair in range(6):
            for candidate in ((False, True) if pair % 2 == 0 else (True, False)):
                encode = build(candidate)
                session = SimpleNamespace(call_id='synthetic', resamplers=SimpleNamespace(provider_input={}))
                engine = SimpleNamespace(_canonicalize_encoding=lambda s: s)
                provider = SimpleNamespace(config=SimpleNamespace(provider_input_encoding='pcm16', provider_input_sample_rate_hz=rate))
                frame = b'\x00\x00' * 160
                start = time.process_time_ns()
                for _ in range(200):
                    encode(engine, session, 'synthetic', provider, frame, 8000)
                results[candidate].append((time.process_time_ns()-start)/200/1000)
        print(logging.getLevelName(level), rate, 'baseline/candidate CPU us/frame', statistics.median(results[False]), statistics.median(results[True]))
