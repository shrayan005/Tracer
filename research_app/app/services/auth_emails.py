"""The emails the login sends (9 Dec 2026): (subject, plain text). Plain text only: no tracking images, no HTML that
a mail client might render differently, and a code or link that is easy to copy."""


def login_code(code: str, minutes: int) -> tuple[str, str]:
    return (f"{code} is your Tracer login code",
            f"Your Tracer login code is:\n\n    {code}\n\n"
            f"It works for {minutes} minutes. Enter it on the login page.\n\n"
            "If you did not just try to log in, someone knows your password: change it with "
            "\"Forgot password?\" on the login page.")


def signup_code(code: str, minutes: int) -> tuple[str, str]:
    return (f"{code} is your Tracer sign-up code",
            f"Your code to create a Tracer account is:\n\n    {code}\n\n"
            f"It works for {minutes} minutes. Enter it on the sign-up page.\n\n"
            "If you did not sign up for Tracer, ignore this email: no account is created without the code.")


def existing_account() -> tuple[str, str]:
    """Sign-up with an address that already has an account. The page shows the same "enter the code" step either
    way (so it doesn't tell strangers which addresses have accounts); this email tells the real owner."""
    return ("Someone tried to sign up to Tracer with your email",
            "Someone just tried to create a Tracer account with this email address, but you already have one.\n\n"
            "If it was you: log in instead, or use \"Forgot password?\" on the login page.\n"
            "If it wasn't you: nothing happened, and no account was created.")


def reset_link(link: str, minutes: int) -> tuple[str, str]:
    return ("Reset your Tracer password",
            f"To choose a new Tracer password, open this link:\n\n{link}\n\n"
            f"It works once, for {minutes} minutes. Setting a new password logs you out everywhere.\n\n"
            "If you did not ask for this, ignore this email: your password stays as it is.")
