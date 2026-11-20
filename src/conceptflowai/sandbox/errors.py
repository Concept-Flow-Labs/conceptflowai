"""Fixed public failures; user source, values and engine errors stay private."""


class SandboxError(RuntimeError):
    def __init__(self, code: str = "SANDBOX_UNAVAILABLE") -> None:
        self.code = code if code in ERROR_CODES else "SANDBOX_UNAVAILABLE"
        super().__init__(ERROR_CODES[self.code])


ERROR_CODES = {
    "SANDBOX_NATIVE_UNAVAILABLE": "Native Python confinement is unavailable on this host.",
    "SANDBOX_RESOURCE_LIMIT": "The Python execution exceeded its local resource allowance.",
    "SANDBOX_UNAVAILABLE": "The isolated Python runner is unavailable.",
    "SANDBOX_POLICY_INVALID": "The isolated runner policy could not be verified.",
    "SANDBOX_REQUEST_INVALID": "The isolated execution request is invalid.",
    "SANDBOX_SOURCE_INVALID": "Provide a Python main(inputs) function with valid syntax.",
    "SANDBOX_INPUT_INVALID": "The Python input must be bounded JSON.",
    "SANDBOX_OUTPUT_INVALID": "The Python result must be bounded JSON.",
    "SANDBOX_OUTPUT_LIMIT": "The Python execution exceeded its output allowance.",
    "SANDBOX_EXECUTION_FAILED": "The Python function could not complete.",
    "SANDBOX_TIMEOUT": "The Python execution exceeded its time allowance.",
    "SANDBOX_CANCELLED": "The Python execution was cancelled.",
    "SANDBOX_CLEANUP_UNCERTAIN": "Isolated runner cleanup needs operator review.",
}
