import signal

from scripts.upgrade_recovery import common


def test_handler_install_and_restore_are_atomic_to_terminal_signals(monkeypatch):
    original = signal.signal
    observations = []

    def observing_signal(number, handler):
        blocked = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        observations.append(set(common.RECOVERY_SIGNALS) <= blocked)
        return original(number, handler)

    monkeypatch.setattr(signal, "signal", observing_signal)
    prior_mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    with common.handling_interrupts(lambda *_: None):
        assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == prior_mask
    assert observations == [True] * (2 * len(common.RECOVERY_SIGNALS))
    assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == prior_mask


def test_child_session_isolation_is_nested_and_scoped_to_cleanup():
    assert common.protected_process_options() == {}
    try:
        with common.protected_cleanup():
            assert common.protected_process_options() == {"start_new_session": True}
            with common.protected_cleanup():
                assert common.protected_process_options() == {"start_new_session": True}
            assert common.protected_process_options() == {"start_new_session": True}
            raise ValueError("invented cleanup failure")
    except ValueError:
        pass
    assert common.protected_process_options() == {}
