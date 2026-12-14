"""
Reset a user's password from the command line, for when nobody can log in
to do it from the app (e.g. the only admin forgot their password).

Runs on the server PC only: it talks straight to the database named in
.env, so it needs access to that machine — it adds no way to reset a
password over the network. The new password is typed at a hidden prompt
(twice), never passed on the command line, so it doesn't end up in shell
history.

Run from the project root with:
    python scripts\\reset_password.py <username>
    python scripts\\reset_password.py            (lists users, then asks)

Also re-activates the user if they had been deactivated, and logs the
reset in the audit log.
"""
import sys
import os
import getpass

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.database import SessionLocal
from app import models
from app.auth import hash_password
from app.audit import log_action

MIN_LENGTH = 6  # same as the app's password forms


def main():
    db = SessionLocal()
    try:
        username = sys.argv[1].strip() if len(sys.argv) > 1 else ""
        if not username:
            print("Users:")
            for u in db.query(models.User).order_by(models.User.username).all():
                state = "" if u.is_active else "  (inactive)"
                print(f"  {u.username:<20} {u.role}{state}")
            username = input("Username to reset: ").strip()

        user = db.query(models.User).filter(models.User.username == username).first()
        if not user:
            print(f"No user named '{username}'.")
            return 1

        password = getpass.getpass(f"New password for {user.username}: ")
        if len(password) < MIN_LENGTH:
            print(f"Password must be at least {MIN_LENGTH} characters. Nothing changed.")
            return 1
        if getpass.getpass("Confirm new password: ") != password:
            print("Passwords don't match. Nothing changed.")
            return 1

        user.password_hash = hash_password(password)
        reactivated = not user.is_active
        user.is_active = True
        log_action(
            db, None, "user", user.id, user.username, "password_reset",
            "Password reset from the server (scripts/reset_password.py)" + ("; user re-activated" if reactivated else ""),
        )
        db.commit()
        print(f"Password for '{user.username}' has been reset." + (" User re-activated." if reactivated else ""))
        print("Log in with it, then change it from Profile if you like.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
