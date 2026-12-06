"""Admin: issue single-use, 48-hour password-setup links (app/invites.py). No password is ever chosen here.

    python scripts/create_invite.py --email devon@school.edu [--email priya@school.edu ...]
                                    [--base-url https://accredo-mdoxyzgrma-uc.a.run.app] [--reset]

Creates each user (without a password) if absent and prints one line per email:
    INVITE <email> <url> expires <UTC time> (new user | existing user)
The URL is a credential until it is used or expires: send it only to that person. On Cloud Run run it as
a job (`accredo-migrate` with overridden args); its output then lands in Cloud Logging, readable by
project log viewers, until the link is used or expires. Issuing a new link deletes the user's unused ones.
--reset is needed to send a link to a user who already has a password.

Exit codes: 0 all issued, 1 any email refused or a database error (the others are still issued).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEFAULT_BASE_URL = "https://accredo-mdoxyzgrma-uc.a.run.app"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--email", action="append", required=True, help="repeat for several people")
    parser.add_argument("--base-url", default=os.environ.get("ACCREDO_BASE_URL", DEFAULT_BASE_URL))
    parser.add_argument("--reset", action="store_true", help="allow a link for a user who has a password")
    args = parser.parse_args(argv)

    from sqlalchemy.exc import SQLAlchemyError
    from app import create_app, db
    from app.invites import INVITE_TTL, InviteError, create_invite

    app = create_app()
    failed = 0
    with app.app_context():
        for email in args.email:
            try:
                user, url, expires_at, created = create_invite(email, args.base_url, reset=args.reset)
            except InviteError as e:
                db.session.rollback()
                print(f"REFUSED {email.strip().lower()} {e.code}: {e.message}")
                failed += 1
                continue
            except SQLAlchemyError as e:
                db.session.rollback()
                print(f"ERROR {email.strip().lower()} database error ({type(e).__name__}); nothing issued for it")
                failed += 1
                continue
            print(f"INVITE {user.email} {url} expires {expires_at.strftime('%Y-%m-%d %H:%M UTC')} "
                  f"({'new user' if created else 'existing user'})")
    print(f"Done: {len(args.email) - failed} issued, {failed} refused; links are single-use and expire "
          f"{int(INVITE_TTL.total_seconds() // 3600)} hours after issue.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
