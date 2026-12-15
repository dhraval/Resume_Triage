class InvalidResumeError(Exception):
    """Permanent document or format error; retrying the same bytes cannot fix it."""


class ZipSafetyError(InvalidResumeError):
    pass
