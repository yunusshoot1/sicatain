"""Authentication helpers shared by account creation and sign in."""
from werkzeug.security import check_password_hash, generate_password_hash


def hash_password(password):
    return generate_password_hash(password, method='scrypt')


def verify_password(stored_password, supplied_password):
    """Support legacy plaintext rows once, then upgrade successful logins."""
    if not stored_password or supplied_password is None:
        return False, False
    if stored_password.startswith(('scrypt:', 'pbkdf2:')):
        try:
            return check_password_hash(stored_password, supplied_password), False
        except (ValueError, TypeError):
            return False, False
    return stored_password == supplied_password, stored_password == supplied_password
