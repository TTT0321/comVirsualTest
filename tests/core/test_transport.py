"""Transport 抽象本身的契约。"""

from __future__ import annotations

import pytest

from remote_serial_tool.core.transport import Transport
from tests.fakes import FakeTransport


def test_transport_cannot_be_instantiated_directly():
    with pytest.raises(TypeError):
        Transport()  # type: ignore[abstract]


def test_transport_requires_the_three_operations():
    class Incomplete(Transport):
        def read(self) -> bytes:
            return b""

    with pytest.raises(TypeError):
        Incomplete()  # type: ignore[abstract]


def test_fake_transport_satisfies_the_abstraction():
    assert isinstance(FakeTransport(), Transport)
