"""Give the client a controlling terminal while keeping SQL on a pipe."""
import fcntl
import os
import pty
import subprocess as sp
import sys
import termios
from contextlib import contextmanager


@contextmanager
def session_with_terminal(binary, *args, **kwargs):
    master, slave = pty.openpty()
    try:
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        # Run setsid and TIOCSCTTY in a fresh interpreter, also in threaded tests.
        with sp.Popen([sys.executable, __file__, str(slave), binary, *args],
                      pass_fds=(slave,), stdin=sp.PIPE, stdout=sp.PIPE,
                      stderr=sp.STDOUT, **kwargs) as p:
            try:
                p.confirm = lambda answer: os.write(master, answer + b"\n")
                yield p
            finally:
                if p.poll() is None:
                    p.kill()
    finally:
        os.close(slave)
        os.close(master)


if __name__ == "__main__":
    os.setsid()
    fd = int(sys.argv[1])
    fcntl.ioctl(fd, termios.TIOCSCTTY, 0)
    os.close(fd)
    os.execv(sys.argv[2], sys.argv[2:])
