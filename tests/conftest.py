import os

import pytest

import _util


@pytest.fixture(autouse=True)
def _repository_root(monkeypatch):
    monkeypatch.chdir(os.path.dirname(_util.SCRIPTS))


@pytest.fixture
def tmp(tmp_path, request):
    d = os.path.join(os.path.realpath(tmp_path), request.function.__name__)  # macOS: /var is /private/var
    os.mkdir(d)
    return d
