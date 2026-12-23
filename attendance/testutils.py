from .auth import issue_token
from .models import Admin, Student, Teacher

ROLE_OF = {Admin: "admin", Teacher: "teacher", Student: "student"}


def sign_in(testcase, user=None):
    """Attach a bearer token for `user` (a new admin by default) to testcase.client."""
    if user is None:
        user = Admin.objects.create(
            name="Test Admin", email=f"admin{Admin.objects.count()}@test.local", password="x"
        )
    token = issue_token(ROLE_OF[type(user)], user)
    testcase.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    return user


def sign_out(testcase):
    testcase.client.defaults.pop("HTTP_AUTHORIZATION", None)
