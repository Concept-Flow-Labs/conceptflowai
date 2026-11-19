"""Keep authorization codes and other query values out of Uvicorn access logs."""

import logging


class AccessQueryRedaction(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5 or not isinstance(args[2], str):
            # Fail closed if the server changes its structured access log format.
            return False
        record.args = (*args[:2], args[2].partition("?")[0], *args[3:])
        return True


def configure_access_redaction() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, AccessQueryRedaction) for item in logger.filters):
        logger.addFilter(AccessQueryRedaction())
