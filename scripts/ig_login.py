"""
Establish an Instagram session interactively, for a deployment that can't.

A cold login from a server gets challenged for an emailed code, and a server has
no way to answer it. So the session is created here instead, where a human can
read their inbox, and then handed to the deployment with scripts/push_session.sh.

The challenge code is read from a file rather than stdin so this also works when
driven by a tool that has no terminal:

    python scripts/ig_login.py                 # paste the code at the prompt
    python scripts/ig_login.py /tmp/code.txt   # or write it into that file

Reuses the device fingerprint from any existing session file, which is what keeps
Instagram from treating the login as a brand-new phone (and challenging it).
"""
import json
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
load_dotenv()

from instagrapi import Client  # noqa: E402

from pipeline.paths import SESSION_DIR, getenv_clean  # noqa: E402

SESSION_FILE = SESSION_DIR / "instagrapi_settings.json"
WAIT_SECONDS = 900


def code_from_file(path: Path):
    """Poll a file for a 6-digit code, so a non-interactive caller can supply one."""
    path.unlink(missing_ok=True)
    print(f"Waiting up to {WAIT_SECONDS}s for a 6-digit code at {path}", flush=True)
    deadline = time.time() + WAIT_SECONDS
    while time.time() < deadline:
        if path.exists():
            digits = "".join(c for c in path.read_text() if c.isdigit())
            if len(digits) >= 6:
                path.unlink(missing_ok=True)
                return digits[:6]
        time.sleep(2)
    raise TimeoutError(f"No code appeared at {path} within {WAIT_SECONDS}s")


def main():
    code_file = Path(sys.argv[1]) if len(sys.argv) > 1 else None

    username = getenv_clean("INSTAGRAM_USERNAME")
    password = getenv_clean("INSTAGRAM_PASSWORD")
    if not username or not password:
        raise SystemExit("INSTAGRAM_USERNAME / INSTAGRAM_PASSWORD missing from .env")

    cl = Client()
    cl.delay_range = [2, 5]

    if SESSION_FILE.exists():
        old = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
        cl.set_device(old.get("device_settings") or {})
        cl.set_user_agent(old.get("user_agent") or "")
        cl.set_uuids(old.get("uuids") or {})
        model = (old.get("device_settings") or {}).get("model", "unknown")
        print(f"Reusing saved device fingerprint: {model}")

    def handler(user, choice):
        print(f"\nInstagram wants a {choice} code for @{user} — check that inbox.", flush=True)
        if code_file:
            return code_from_file(code_file)
        return input("Enter the 6-digit code: ").strip()

    cl.challenge_code_handler = handler

    print(f"Logging in as @{username}...", flush=True)
    cl.login(username, password)
    # Save before anything else can fail, so a working session is never lost.
    SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    cl.dump_settings(SESSION_FILE)
    print(f"Session saved to {SESSION_FILE}")
    print(f"Logged in as @{cl.account_info().username}")
    print("\nNow push it to the deployment:  ./scripts/push_session.sh")


if __name__ == "__main__":
    main()
