class OrchestratorError(RuntimeError):
    """The orchestrator failed a turn. Its message is always a stable code
    (`orchestrator_error`, `turn_timeout`, ...), never raw exception/OpenClaw text, so
    callers may relay it. Any other RuntimeError is NOT safe to relay (#228).
    `upstream_code`: OpenClaw's `details.code` of a refused `chat.send`, if it is a plain
    identifier; it only decides inside the gateway, never goes to a client."""

    def __init__(self, code: str, upstream_code: str | None = None) -> None:
        super().__init__(code)
        self.upstream_code = upstream_code
