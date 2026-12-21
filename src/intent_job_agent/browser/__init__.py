"""Browser identity, process supervision and local notifications."""

from ..domain import InvariantError


class BrowserIdentityLost(InvariantError):
    pass


class ChromeDown(OSError):
    """The applying Chrome does not answer on its debugging port."""
