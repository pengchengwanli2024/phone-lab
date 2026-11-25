"""Advisory whole-file locks for the small ``fcntl.flock`` subset used here.

POSIX builds forward to the standard ``fcntl`` module unchanged. Windows has no
``fcntl``; the same exclusive lock (blocking and non-blocking) is provided with
``msvcrt.locking`` on the first byte of the file. Only ``LOCK_EX`` and
``LOCK_EX | LOCK_NB`` are exercised by this project, so no shared-lock or
explicit-unlock emulation is attempted: the lock lives with the open handle and
is released when that handle closes or the process exits.
"""
import sys

if sys.platform != 'win32':
    import fcntl

    LOCK_EX = fcntl.LOCK_EX
    LOCK_NB = fcntl.LOCK_NB
    flock = fcntl.flock
else:
    import errno
    import msvcrt
    import os
    import time

    LOCK_EX = 0x2
    LOCK_NB = 0x4
    _LK_NBLCK = 2
    # Keep retrying a blocking lock well past a slow start instead of surfacing
    # a spurious failure; the deadline only bounds truly stuck peers.
    _BLOCKING_DEADLINE = 60.0
    _CONTENDED = (errno.EACCES, errno.EDEADLK, errno.EBADF)
    _WOULD_BLOCK = 'resource temporarily unavailable'

    def flock(descriptor, operation):
        if operation & LOCK_EX != LOCK_EX:
            raise ValueError('unsupported_lock_operation')
        # Mirror fcntl.flock, which accepts a descriptor or a file object.
        fd = descriptor.fileno() if hasattr(descriptor, 'fileno') else descriptor
        position = os.lseek(fd, 0, os.SEEK_CUR)
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            if operation & LOCK_NB:
                try:
                    msvcrt.locking(fd, _LK_NBLCK, 1)
                except OSError as error:
                    if error.errno in _CONTENDED:
                        raise BlockingIOError(errno.EWOULDBLOCK, _WOULD_BLOCK) from None
                    raise
                return
            deadline = time.monotonic() + _BLOCKING_DEADLINE
            while True:
                try:
                    msvcrt.locking(fd, _LK_NBLCK, 1)
                    return
                except OSError as error:
                    if error.errno not in _CONTENDED:
                        raise
                    if time.monotonic() >= deadline:
                        raise BlockingIOError(errno.EWOULDBLOCK, _WOULD_BLOCK) from None
                    time.sleep(0.05)
        finally:
            os.lseek(fd, position, os.SEEK_SET)
