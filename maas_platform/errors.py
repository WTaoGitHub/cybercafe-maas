class ServiceError(Exception):
    def __init__(self, code, message, status=400, retryable=False, *, transient_before_grant=False, timeout_phase=None):
        super().__init__(message)
        self.timeout_phase = timeout_phase
        self.transient_before_grant = transient_before_grant
        self.code, self.message, self.status, self.retryable = code, message, status, retryable
