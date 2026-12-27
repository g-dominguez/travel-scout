import socket

import pytest
from pytest_socket import SocketBlockedError


def test_tests_cannot_open_network_connections():
    with pytest.raises(SocketBlockedError):
        socket.create_connection(("example.com", 443))
