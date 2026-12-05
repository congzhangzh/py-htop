"""py-htop-ctl: the client of py-htop's debug IPC channel (`py-htop --ipc`).

Placeholder: the channel (a Unix socket, a named pipe on Windows, owner-only) and its
commands (screen as text, state, timings, send keys) are a component's work.
"""
import sys


def main() -> int:
    print("py-htop-ctl: the IPC channel is not built yet", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
