import os

import pytest

import _util


@pytest.fixture(autouse=True)
def _repository_root(monkeypatch):
    monkeypatch.chdir(os.path.dirname(_util.SCRIPTS))


@pytest.fixture
def tmp(tmp_path):
    d = os.path.join(os.path.realpath(tmp_path), "t")  # resolved (macOS /var); short (MAX_PATH)
    os.mkdir(d)
    return d
