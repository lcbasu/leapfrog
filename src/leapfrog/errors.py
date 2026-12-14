"""Every failure Leapfrog reports to a user. Each message says what to do next."""

from __future__ import annotations


class LeapfrogError(Exception):
    """Base class: the CLI prints the message and exits non-zero, without a traceback."""


class ConfigError(LeapfrogError):
    """A flag, spec file or environment variable is missing or invalid."""


class SourceError(LeapfrogError):
    """The repo to upgrade could not be found, cloned or copied."""


class SandboxError(LeapfrogError):
    """The isolated test environment could not be built or the suite could not run."""


class CodemodError(LeapfrogError):
    """The bump-pydantic baseline failed."""


class ProviderError(LeapfrogError):
    """A model call failed.

    `fatal` errors (bad key, unknown model) stop the run: every later call would fail too.
    Non-fatal errors fail only the file being upgraded.
    """

    def __init__(self, message: str, *, fatal: bool = False) -> None:
        super().__init__(message)
        self.fatal = fatal


class BudgetExceededError(LeapfrogError):
    """The next model call could push spend past --max-usd, so it was not sent."""
