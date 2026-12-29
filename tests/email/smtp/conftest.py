import pytest

from .fake_imap import FakeIMAP


@pytest.fixture
def serve():
    """Start fake IMAP servers that stop with the test."""
    started = []

    def start(folders, **options):
        started.append(FakeIMAP(folders, **options))
        return started[-1]

    yield start
    for fake in started:
        fake.close()
