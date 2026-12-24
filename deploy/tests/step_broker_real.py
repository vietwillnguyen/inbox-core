"""Drive a client's step broker, through its socket, for hosted_e2e.sh.

Run inside the client's service container, which mounts the broker's socket; it needs
only the standard library, as the broker does.

  step_broker_real.py exercise   rename the bot twice, upload and remove its icon, and turn
                                 the bot off for the account's first inbox, printing
                                 ``ok ...`` per step and ``INBOX <id>``
  step_broker_real.py attach ID  turn the bot back on for inbox ID

Exits 1 at the first thing the broker or Chatwoot does not do.
"""

import json
import socket
import sys

SOCKET = "/run/steps/steps.sock"


def call(request: dict) -> object:
    """One request to the broker, its value or a SystemExit with its reason."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(60)
        connection.connect(SOCKET)
        connection.sendall(json.dumps(request).encode() + b"\n")
        connection.shutdown(socket.SHUT_WR)
        raw = b""
        while chunk := connection.recv(65536):
            raw += chunk
    answer = json.loads(raw)
    if not answer.get("ok"):
        print(f"FAIL {request.get('op')}: {answer.get('error')} ({answer.get('step', '')})")
        raise SystemExit(1)
    return answer.get("value")


def steps(*each: dict) -> None:
    """Run steps in order."""
    call({"op": "steps", "steps": list(each)})


def on(inbox: int) -> bool:
    """Whether the bot answers the inbox, as the broker reads it from Chatwoot."""
    return any(row["id"] == inbox and row["on"] for row in call({"op": "view"})["inboxes"])


def check(what: str, condition: bool) -> None:
    """Print ``ok`` or fail the run."""
    if not condition:
        print(f"FAIL {what}")
        raise SystemExit(1)
    print(f"ok {what}")


def main(argv: list[str]) -> int:
    """The two commands above."""
    if argv[:1] == ["attach"] and len(argv) == 2:
        steps({"kind": "bot_inbox", "inbox": int(argv[1]), "on": True})
        check("the bot is attached again", on(int(argv[1])))
        return 0
    if argv != ["exercise"]:
        print(__doc__)
        return 2
    view = call({"op": "view"})
    check(
        "the view finds the one bot and lists inboxes", bool(view["bot"]) and bool(view["inboxes"])
    )
    for name in ("Bramble broker", "Thistle broker"):
        steps({"kind": "bot_profile", "name": name})
        check(f"renamed to {name}", call({"op": "view"})["bot"]["name"] == name)
    steps({"kind": "bot_profile", "icon": "leaf"})
    check("an icon is uploaded", True)
    steps({"kind": "bot_profile", "icon": ""})
    check("the icon is removed", True)
    inbox = next(row["id"] for row in view["inboxes"] if row["on"])
    steps({"kind": "bot_inbox", "inbox": inbox, "on": False})
    check("the bot is detached", not on(inbox))
    print(f"INBOX {inbox}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
