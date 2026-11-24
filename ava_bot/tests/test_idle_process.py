# SPDX-License-Identifier: Elastic-2.0
"""A disconnected bot stays offline until shutdown, including during first start."""

from unittest.mock import Mock
import socket


def test_unconfigured_main_pairs_without_opening_any_socket(monkeypatch):
    from ava_bot.main import run

    monkeypatch.delenv("AVA_BOT_ENABLED", raising=False)
    pairing = Mock()
    stop = Mock()
    monkeypatch.setattr(socket, "socket", Mock(side_effect=AssertionError("unexpected socket")))
    run(pairing=pairing, stop=stop)
    pairing.ensure.assert_called_once_with()
    stop.wait.assert_called_once_with()


def test_explicit_disabled_runtime_waits_without_publishing_identity(monkeypatch):
    from ava_bot.main import run

    pairing, stop = Mock(), Mock()
    monkeypatch.setenv("AVA_BOT_ENABLED", "false")
    run(pairing=pairing, stop=stop)
    pairing.ensure.assert_not_called()
    stop.wait.assert_called_once_with()
