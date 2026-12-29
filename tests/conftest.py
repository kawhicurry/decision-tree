"""Fail closed against live model execution from any test, including detached hooks."""

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def synthetic_codex(monkeypatch):
    binary = Path(__file__).parent.resolve() / "bin" / "codex"
    assert os.access(binary, os.X_OK)
    monkeypatch.setenv("PATH", str(binary.parent) + os.pathsep + os.environ["PATH"])
