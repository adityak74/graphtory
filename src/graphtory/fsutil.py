"""Small file helpers shared by the dream store, skills and repo cache: an flock'd critical section and atomic writes."""
import contextlib
import fcntl
import os
import tempfile


@contextlib.contextmanager
def locked(path: str):
    """Exclusive cross-process lock on `path` (the lock file is created next to it, never the data file itself)."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def atomic_write(path: str, text: str) -> None:
    """Temp file + fsync + replace: a crash leaves the old file or the new one, never a truncated one."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
