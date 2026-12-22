"""Offline byte/state regression and paired benchmark; run from repo root.

PYTHONPATH=. .venv/bin/python tools/benchmarks/audio804.py --baseline /tmp/baseline-resampler.py
No services, network, or audio devices are accessed.
"""
import pathlib
import argparse
import time
import statistics
import numpy as np
from src.audio.resampler import resample_audio

# Supply a trusted copy from the release being compared.
parser = argparse.ArgumentParser()
parser.add_argument('--baseline', required=True, help='Unmodified resampler.py from the compared revision')
args = parser.parse_args()
source = pathlib.Path(args.baseline).read_text()
namespace = {}
exec(compile(source, '<baseline>', 'exec'), namespace)
reference = namespace['resample_audio']
rng = np.random.default_rng(804)
for mode in ('linear', 'bandlimited'):
    actual_state = baseline_state = None
    for index in range(1200):
        source_rate, target_rate = ((8000, 16000), (16000, 8000), (8000, 8000), (24000, 8000))[index % 4] if index % 11 == 0 else (8000, 16000)
        if index % 37 == 0:  # interruption/reconnect clears per-stream history
            actual_state = baseline_state = None
        count = int(rng.choice([0, 1, 2, 7, 80, 160, 320, 641]))
        frame = rng.integers(-32768, 32768, count, dtype=np.int16)
        if count > 1:
            frame[:2] = [-32768, 32767]
        expected, baseline_state = reference(frame.tobytes(), source_rate, target_rate, state=baseline_state, mode=mode)
        actual, actual_state = resample_audio(frame.tobytes(), source_rate, target_rate, state=actual_state, mode=mode)
        assert actual == expected
        assert repr(actual_state) == repr(baseline_state)
print('2400 mixed lifecycle byte/state comparisons passed')
frame = rng.integers(-32768, 32768, 160, dtype=np.int16).tobytes()
timings = { 'baseline': [], 'candidate': [] }
for pair in range(12):
    order = [('baseline', reference), ('candidate', resample_audio)]
    if pair % 2:
        order.reverse()
    for name, function in order:
        start = time.perf_counter_ns()
        state = (0.0,)
        for _ in range(5000):
            _, state = function(frame, 8000, 16000, state=state)
        timings[name].append((time.perf_counter_ns() - start) / 5000 / 1000)
for name, samples in timings.items():
    print(name, 'median microseconds/frame', statistics.median(samples))
