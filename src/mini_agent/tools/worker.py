"""Private subprocess protocol. Input is trusted, host-created Python code, not model data."""
import contextlib
import sys

import cloudpickle


def main():
    output = sys.stdout.buffer
    func, args, kwargs = cloudpickle.loads(sys.stdin.buffer.read())
    try:
        with contextlib.redirect_stdout(sys.stderr):
            value = func(*args, **kwargs)
        payload = (True, value)
    except BaseException as exc:
        payload = (False, exc)
    output.write(cloudpickle.dumps(payload))
    output.flush()


if __name__ == "__main__":
    main()
