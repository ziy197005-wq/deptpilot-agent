from contextlib import ExitStack
from unittest.mock import Mock

import pytest

from scripts import launch_lab as lab


def test_existing_page(monkeypatch):
    monkeypatch.setattr(lab, "ready", lambda: True)
    show = Mock()
    monkeypatch.setattr(lab, "show", show)
    assert lab.preflight() == 2
    show.assert_called_once()


@pytest.mark.parametrize("free,names,use_model", [
    (3.9, [], False), (5, ["qwen3.5:2b"], False), (5, ["qwen3.5:2b", "bge-m3:latest"], True)
])
def test_memory_and_models(monkeypatch, free, names, use_model):
    monkeypatch.setattr(lab, "available_gib", lambda: free)
    monkeypatch.setattr(lab, "probe", lambda url: {"models":[{"name":n} for n in names]})
    start = Mock()
    monkeypatch.setattr(lab.subprocess, "Popen", start)
    with ExitStack() as stack:
        assert lab.models(stack) is use_model
    start.assert_not_called()


def test_model_tunnel_cleanup(monkeypatch):
    from contextlib import nullcontext
    monkeypatch.setenv("KEY", "key")
    monkeypatch.setattr(lab.subprocess, "call", lambda cmd: 3)
    proc = Mock()
    proc.poll.return_value = None
    start = Mock(return_value=proc)
    monkeypatch.setattr(lab.subprocess, "Popen", start)
    monkeypatch.setattr(lab, "models", lambda stack: True)
    monkeypatch.setattr(lab, "memory_probe", lambda: nullcontext(12345))
    monkeypatch.setattr(lab, "ready", lambda: True)
    monkeypatch.setattr(lab, "show", lambda: None)
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    lab.run("auto", "guest", "hosts")
    args = start.call_args.args[0]
    assert "127.0.0.1:11435:127.0.0.1:12345" in args
    assert "NANOBOT_RAG_HOST_GUARD=1" in args[-1]
    proc.terminate.assert_called_once()
