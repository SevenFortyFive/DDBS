"""Failure type shared by every layer.

A :class:`Problem` is the only exception the HTTP layer turns into a user-facing
response. Anything else is treated as an internal error and logged.
"""


class Problem(Exception):
    """A request failure with a status and a message safe to return to callers."""

    def __init__(self, status, message):
        self.status = status
        self.message = message
        super().__init__(message)
