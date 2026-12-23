"""Token authentication and role checks for the AttendX API.

Every portal (admin, teacher, student) signs in through /login/ and receives a
bearer token. Views declare which roles may call them with @require_role.
"""

import secrets
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.contrib.auth.hashers import check_password, identify_hasher, make_password
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import Admin, AuthToken, Student, Teacher

USER_MODELS = {"admin": Admin, "teacher": Teacher, "student": Student}


class Principal:
    """The signed-in user attached to request.auth."""

    def __init__(self, role, user, token):
        self.role = role
        self.user = user
        self.token = token

    @property
    def id(self):
        return self.user.id

    def is_admin(self):
        return self.role == "admin"


def hash_password(raw):
    return make_password(raw)


def is_hashed(encoded):
    try:
        identify_hasher(encoded)
        return True
    except (ValueError, TypeError):
        return False


def verify_password(user, raw):
    """Check a password, upgrading a legacy plain-text value to a hash on success."""
    if not raw or not user.password:
        return False
    if is_hashed(user.password):
        return check_password(raw, user.password)
    if secrets.compare_digest(str(user.password), str(raw)):
        user.password = hash_password(raw)
        user.save(update_fields=["password"])
        return True
    return False


def issue_token(role, user):
    token = AuthToken.objects.create(
        key=secrets.token_hex(32), user_type=role, user_id=user.id
    )
    return token.key


def token_expired(token):
    ttl = timedelta(days=getattr(settings, "AUTH_TOKEN_TTL_DAYS", 30))
    return token.created_at < timezone.now() - ttl


def principal_for(request):
    header = request.headers.get("Authorization", "")
    scheme, _, key = header.partition(" ")
    if scheme.lower() != "bearer" or not key.strip():
        return None
    token = AuthToken.objects.filter(key=key.strip()).first()
    if token is None:
        return None
    if token_expired(token):
        token.delete()
        return None
    model = USER_MODELS.get(token.user_type)
    user = model.objects.filter(id=token.user_id).first() if model else None
    if user is None:
        token.delete()
        return None
    return Principal(token.user_type, user, token)


def revoke_tokens(role, user_id):
    AuthToken.objects.filter(user_type=role, user_id=user_id).delete()


def _deny(message, status):
    return JsonResponse({"success": False, "message": message}, status=status)


def require_role(*roles):
    """Allow only signed-in users whose role is listed (any role if none listed)."""

    def decorator(view):
        @csrf_exempt
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            principal = principal_for(request)
            if principal is None:
                return _deny("Your session has expired. Please sign in again.", 401)
            if roles and principal.role not in roles:
                return _deny("You do not have permission to do that.", 403)
            request.auth = principal
            return view(request, *args, **kwargs)

        return wrapper

    return decorator
