"""Descriptor-relative I/O and Linux atomic no-clobber publication."""
import ctypes
import errno
import os
import stat
from pathlib import Path


class ConversionError(Exception):
    pass


DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def open_dir(path):
    path = Path(os.path.abspath(path))
    fd = os.open('/', DIR_FLAGS)
    try:
        for part in path.parts[1:]:
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_relative(root_fd, relative, directory=False):
    parts = Path(relative).parts
    if not parts or any(p in ('..', '/') for p in parts):
        raise ConversionError(f'Unsafe relative path: {relative!r}')
    fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        result = os.open(parts[-1], DIR_FLAGS if directory else
                         os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        if not directory and not stat.S_ISREG(os.fstat(result).st_mode):
            os.close(result)
            raise ConversionError(f'Not a regular file: {relative!r}')
        return result
    finally:
        os.close(fd)


def signature(st):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def rename_new(src_fd, src, dst_fd, dst):
    # Linux renameat2(RENAME_NOREPLACE) never replaces even an empty directory.
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, 'renameat2'):
        raise ConversionError('Atomic no-clobber publication requires Linux renameat2')
    fn = libc.renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(src_fd, os.fsencode(src), dst_fd, os.fsencode(dst), 1):
        error = ctypes.get_errno()
        if error in (errno.ENOSYS, errno.EINVAL):
            raise ConversionError('Filesystem does not support no-clobber publication')
        raise OSError(error, os.strerror(error), dst)
