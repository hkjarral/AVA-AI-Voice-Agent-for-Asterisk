"""Compare specialized interpolation with the unchanged general algorithm."""
import numpy as np
import pytest
from src.audio.resampler import resample_audio


@pytest.mark.parametrize('previous', [None, (), ('invalid',), (float('nan'),), (float('inf'),), (-32769,), (32768,), (-32768,), (32767,), (-0.25,), (32766.75,)])
def test_stateful_double_rate_matches_general_interpolation(previous):
    rng = np.random.default_rng(804)
    specialized_state = general_state = previous
    for count in (0, 1, 2, 160, 7, 641, 80, 0, 320):
        frame = rng.integers(-32768, 32768, count, dtype=np.int16)
        if count >= 2:
            frame[:2] = [-32768, 32767]
        # bandlimited upsampling intentionally retains the original linear path.
        with np.errstate(invalid='ignore'):
            expected, general_state = resample_audio(frame.tobytes(), 8000, 16000, state=general_state, mode='bandlimited')
            actual, specialized_state = resample_audio(frame.tobytes(), 8000, 16000, state=specialized_state)
        assert actual == expected
        assert repr(specialized_state) == repr(general_state)
