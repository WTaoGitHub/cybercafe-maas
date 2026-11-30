"""Bearer authentication for private operator endpoints."""
from hmac import compare_digest
import os
import stat

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer


def private_key(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError('Expected a private operator key file')
        key = handle.read(4097).strip()
    if not 32 <= len(key) <= 4096 or any(value < 33 or value > 126 for value in key):
        raise ValueError('Invalid operator key')
    return key


def operator_bearer(key_file, scheme):
    auth = HTTPBearer(auto_error=False, scheme_name=scheme)

    def operator(credentials: HTTPAuthorizationCredentials | None = Depends(auth)):
        if not key_file:
            raise HTTPException(404)
        try:
            key = private_key(key_file)
        except (OSError, ValueError):
            raise HTTPException(503, {'code': 'CONTROL_UNAVAILABLE', 'message': 'Operator authentication unavailable'}) from None
        if credentials is None or not compare_digest(credentials.credentials.encode(), key):
            raise HTTPException(401, headers={'WWW-Authenticate': 'Bearer'})

    return operator
