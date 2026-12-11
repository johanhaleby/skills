"""Run a command with its stdin, stdout and stderr on temporary files instead of pipes.

On Darwin 27 a pipe holds 512 bytes, and select, poll and kqueue report its write end as ready
even when it is full. subprocess.run given input and capture_output writes the input once the
pipe reads as ready, so it blocks in that write as soon as the child stops reading to wait
on its own full stdout, and the timeout is never checked. A file never fills.

Standard library only.
"""

import subprocess
import tempfile


def run(args, input=None, env=None, cwd=None, timeout=None):
    """subprocess.run(args, input=input, capture_output=True, ...) without a pipe."""
    with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as stdout, \
            tempfile.TemporaryFile() as stderr:
        if input is not None:
            stdin.write(input)
            stdin.seek(0)
        completed = subprocess.run(args, stdin=None if input is None else stdin,
                                   stdout=stdout, stderr=stderr, env=env, cwd=cwd,
                                   timeout=timeout)
        stdout.seek(0)
        stderr.seek(0)
        return subprocess.CompletedProcess(args, completed.returncode, stdout.read(),
                                           stderr.read())
