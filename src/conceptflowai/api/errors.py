"""Safe API errors; dependency details and credentials never enter responses."""


class APIError(Exception):
    def __init__(self, status: int, code: str, message: str, *, retryable: bool = False) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable
