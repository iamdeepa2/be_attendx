import json

from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, F, OuterRef, Prefetch, Q
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.csrf import csrf_exempt

from .auth import (
    USER_MODELS,
    hash_password,
    issue_token,
    require_role,
    revoke_tokens,
    verify_password,
)
from .models import (
    Attendance,
    AuthToken,
    Classroom,
    Notice,
    Student,
    Subject,
    Teacher,
    TeachingAssignment,
)

MIN_PASSWORD_LENGTH = 6
MAX_NOTICE_PHOTO_CHARS = 3_000_000  # ~2 MB image once base64-encoded


def ok(message="", **extra):
    return JsonResponse({"success": True, "message": message, **extra})


def fail(message, status=400, **extra):
    return JsonResponse({"success": False, "message": message, **extra}, status=status)


def not_found(message):
    return fail(message, 404)


def method_not_allowed():
    return fail("Method not allowed.", 405)


def forbidden(message="You do not have permission to do that."):
    return fail(message, 403)


def read_body(request):
    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def read_id(data, key):
    value = data.get(key)
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def read_date(value):
    try:
        return parse_date(value or "")
    except (TypeError, ValueError):
        return None


def get_or_none(model, pk):
    try:
        return model.objects.get(id=pk)
    except (ObjectDoesNotExist, TypeError, ValueError):
        return None


def valid_email(email):
    try:
        validate_email(email)
        return True
    except ValidationError:
        return False


def person_row(person):
    return {
        "id": person.id,
        "name": person.name,
        "email": person.email,
        "phone": person.phone,
    }


def name_row(obj):
    return {"id": obj.id, "name": obj.name}


def attendance_row(record):
    return {
        "id": record.id,
        "teacher_id": record.teacher_id,
        "student_id": record.student_id,
        "student_name": record.student.name,
        "subject_id": record.subject_id,
        "subject_name": record.subject.name,
        "teacher_name": record.teacher.name if record.teacher_id else None,
        "classroom_id": record.classroom_id,
        "classroom_name": record.classroom.name if record.classroom_id else None,
        "date": record.date,
        "present": record.present,
    }


def profile(role, user):
    return {
        "user_id": user.id,
        "name": user.name,
        "email": user.email,
        "phone": getattr(user, "phone", "") or "",
        "user_type": role,
    }


# ---------------------------------------------------------------- sessions


@csrf_exempt
def login(request):
    if request.method != "POST":
        return method_not_allowed()

    data = read_body(request)
    role = data.get("user_type")
    model = USER_MODELS.get(role)
    if model is None:
        return fail("Choose the admin, teacher or student portal.")

    email = (data.get("email") or "").strip()
    password = data.get("password") or ""
    if not email or not password:
        return fail("Enter your email and password.")

    user = model.objects.filter(email__iexact=email).first()
    if user is None or not verify_password(user, password):
        return fail("Invalid email or password.")

    return ok(f"Welcome, {user.name}.", token=issue_token(role, user), **profile(role, user))


@require_role()
def me(request):
    if request.method != "GET":
        return method_not_allowed()
    return ok(**profile(request.auth.role, request.auth.user))


@require_role()
def logout(request):
    if request.method != "POST":
        return method_not_allowed()
    request.auth.token.delete()
    return ok("Signed out.")


@require_role()
def change_password(request):
    if request.method != "POST":
        return method_not_allowed()
    data = read_body(request)
    user = request.auth.user
    if not verify_password(user, data.get("current_password") or ""):
        return fail("Your current password is incorrect.")
    new = data.get("new_password") or ""
    if len(new) < MIN_PASSWORD_LENGTH:
        return fail(f"Use at least {MIN_PASSWORD_LENGTH} characters for the new password.")
    user.password = hash_password(new)
    user.save(update_fields=["password"])
    # Sign out every other device; keep this session.
    AuthToken.objects.filter(
        user_type=request.auth.role, user_id=user.id
    ).exclude(id=request.auth.token.id).delete()
    return ok("Password updated.")


# ---------------------------------------------------------------- admin CRUD


def crud(request, model, *, label, name_label, contact=False,
         unique_name=False, classroom_field=None, order_by=None,
         list_rows=None, on_duplicate=None, role=None):

    if request.method == "GET":
        rows = model.objects.all()
        if order_by:
            rows = rows.order_by(order_by)
        if list_rows:
            return JsonResponse(list_rows(rows), safe=False)
        to_row = person_row if contact else name_row
        return JsonResponse([to_row(o) for o in rows], safe=False)

    data = read_body(request)

    if request.method == "POST":
        return create_record(
            model, data, label, name_label,
            contact=contact,
            unique_name=unique_name,
            classroom_field=classroom_field,
            on_duplicate=on_duplicate,
        )

    if request.method == "PUT":
        return update_record(
            model, data, label, name_label,
            contact=contact,
            unique_name=unique_name,
            role=role,
        )

    if request.method == "DELETE":
        object_id = read_id(data, "id")
        deleted, _ = model.objects.filter(id=object_id).delete()
        if not deleted:
            return not_found(f"{label} not found.")
        if role:
            revoke_tokens(role, object_id)
        return ok(f"{label} deleted")

    return method_not_allowed()


def contact_errors(data, *, require_password):
    email = (data.get("email") or "").strip()
    if not email:
        return "Enter an email."
    if not valid_email(email):
        return "Enter a valid email address."
    if len((data.get("phone") or "").strip()) > 15:
        return "Use at most 15 characters for the contact number."
    password = data.get("password") or ""
    if (require_password or password) and len(password) < MIN_PASSWORD_LENGTH:
        return f"Use a password of at least {MIN_PASSWORD_LENGTH} characters."
    return None


def create_record(model, data, label, name_label, *, contact, unique_name,
                  classroom_field, on_duplicate):
    name = (data.get("name") or "").strip()
    if not name:
        return fail(f"Enter a {name_label}.")

    email = (data.get("email") or "").strip() if contact else ""
    if contact:
        error = contact_errors(data, require_password=True)
        if error:
            return fail(error)

    if on_duplicate:
        reply = on_duplicate(model, email)
        if reply is not None:
            return reply

    if unique_name and model.objects.filter(name__iexact=name).exists():
        return fail(f"A {label.lower()} with this name already exists.")

    fields = {"name": name}
    if contact:
        fields.update(
            email=email,
            phone=(data.get("phone") or "").strip(),
            password=hash_password(data["password"]),
        )
    try:
        obj = model.objects.create(**fields)
    except IntegrityError:
        return fail(f"A {label.lower()} with this email already exists.")

    classroom, warning = add_to_classroom(obj, classroom_field, data.get("classroom_id"))
    if warning:
        return ok(warning, id=obj.id)
    if classroom:
        return ok(f"{obj.name} created and added to {classroom.name}", id=obj.id)
    return ok(f"{label} added", id=obj.id)


def update_record(model, data, label, name_label, *, contact, unique_name, role):
    obj = get_or_none(model, data.get("id"))
    if obj is None:
        return not_found(f"{label} not found.")

    name = (data.get("name") or "").strip()
    if not name:
        return fail(f"Enter a {name_label}.")

    if unique_name and model.objects.filter(name__iexact=name).exclude(id=obj.id).exists():
        return fail(f"A {label.lower()} with this name already exists.")

    password_changed = False
    if contact:
        error = contact_errors(data, require_password=False)
        if error:
            return fail(error)
        obj.email = data["email"].strip()
        if "phone" in data:
            obj.phone = (data.get("phone") or "").strip()
        if data.get("password"):
            obj.password = hash_password(data["password"])
            password_changed = True

    obj.name = name
    try:
        obj.save()
    except IntegrityError:
        return fail(f"A {label.lower()} with this email already exists.")
    if password_changed and role:
        revoke_tokens(role, obj.id)
    return ok(f"{label} updated")


def add_to_classroom(obj, field, classroom_id):
    if not field or classroom_id in (None, ""):
        return None, ""
    classroom = get_or_none(Classroom, classroom_id)
    if classroom is None:
        return None, "Classroom not found. Record saved without a classroom."
    getattr(classroom, field).add(obj)
    return classroom, ""


def existing_teacher_reply(model, email):
    existing = model.objects.filter(email__iexact=email).first()
    if existing is None:
        return None
    return fail(
        f"{existing.name} ({existing.email}) already exists. "
        "Assign this teacher to the classroom instead of creating a new one.",
        existing_teacher_id=existing.id,
        existing_teacher_name=existing.name,
    )


def classroom_rows(classrooms):
    return [
        {
            "id": c.id,
            "name": c.name,
            "student_count": c.student_count,
            "teacher_count": c.teacher_count,
            "subject_count": c.subject_count,
            "assignment_count": c.assignment_count,
        }
        for c in classrooms.annotate(
            student_count=Count("students", distinct=True),
            teacher_count=Count("teachers", distinct=True),
            subject_count=Count("subjects", distinct=True),
            assignment_count=Count("teaching_assignments", distinct=True),
        ).order_by("id")
    ]


def student_rows(students):
    rooms = Prefetch("classrooms", queryset=Classroom.objects.order_by("name"))
    return [
        {**person_row(s), "classrooms": [name_row(c) for c in s.classrooms.all()]}
        for s in students.order_by("name").prefetch_related(rooms)
    ]


def teacher_rows(teachers):
    rooms = Prefetch("classrooms", queryset=Classroom.objects.order_by("name"))
    return [
        {
            **person_row(t),
            "classrooms": [name_row(c) for c in t.classrooms.all()],
            "assignment_count": t.assignment_count,
        }
        for t in teachers.annotate(
            assignment_count=Count("teaching_assignments", distinct=True)
        ).prefetch_related(rooms)
    ]


@require_role("admin")
def students(request):
    return crud(
        request, Student,
        label="Student", name_label="name",
        contact=True, classroom_field="students",
        list_rows=student_rows, role="student",
    )


@require_role("admin")
def teachers(request):
    return crud(
        request, Teacher,
        label="Teacher", name_label="name",
        contact=True, classroom_field="teachers",
        order_by="name", on_duplicate=existing_teacher_reply,
        list_rows=teacher_rows, role="teacher",
    )


@require_role("admin")
def subjects(request):
    return crud(
        request, Subject,
        label="Subject", name_label="subject name",
        unique_name=True, classroom_field="subjects", order_by="name",
    )


@require_role("admin")
def classrooms(request):
    return crud(
        request, Classroom,
        label="Classroom", name_label="classroom name",
        unique_name=True, list_rows=classroom_rows,
    )


def teaching_for(classroom, teacher, classroom_subjects):
    assigned_ids = set(
        TeachingAssignment.objects.filter(
            classroom=classroom, teacher=teacher
        ).values_list("subject_id", flat=True)
    )
    assigned = [row for row in classroom_subjects if row["id"] in assigned_ids]
    available = [row for row in classroom_subjects if row["id"] not in assigned_ids]
    return assigned, available


@require_role("admin")
def classroom_detail(request, classroom_id):
    if request.method != "GET":
        return method_not_allowed()

    classroom = get_or_none(Classroom, classroom_id)
    if classroom is None:
        return not_found("Classroom not found.")

    students = classroom.students.all().order_by("name")
    teachers = classroom.teachers.all().order_by("name")
    subjects = classroom.subjects.all().order_by("name")
    subject_rows = [name_row(s) for s in subjects]

    teacher_rows = []
    for teacher in teachers:
        assigned, available = teaching_for(classroom, teacher, subject_rows)
        teacher_rows.append(
            {**person_row(teacher), "subjects": assigned,
             "available_subjects": available}
        )

    return ok(
        id=classroom.id,
        name=classroom.name,
        student_count=students.count(),
        teacher_count=teachers.count(),
        subject_count=subjects.count(),
        students=[person_row(s) for s in students],
        teachers=teacher_rows,
        subjects=subject_rows,
        available_students=available_people(Student, classroom.students),
        available_teachers=available_people(Teacher, classroom.teachers),
        available_subjects=available_names(Subject, classroom.subjects),
    )


def available_people(model, assigned):
    return [
        {"id": o.id, "name": o.name, "email": o.email}
        for o in model.objects.exclude(
            id__in=assigned.values_list("id", flat=True)
        ).order_by("name")
    ]


def available_names(model, assigned):
    return [
        name_row(o)
        for o in model.objects.exclude(
            id__in=assigned.values_list("id", flat=True)
        ).order_by("name")
    ]


def membership(request, classroom_id, model, field, id_key, label):
    classroom = get_or_none(Classroom, classroom_id)
    if classroom is None:
        return not_found("Classroom not found.")

    if request.method == "GET":
        assigned = getattr(classroom, field).all().order_by("name")
        to_row = name_row if model is Subject else person_row
        rows = [to_row(o) for o in assigned]
        return ok(
            classroom_id=classroom.id,
            classroom_name=classroom.name,
            count=len(rows),
            **{id_key.replace("_id", "s"): rows},
        )

    if request.method not in ("POST", "DELETE"):
        return method_not_allowed()

    data = read_body(request)
    object_id = read_id(data, id_key)
    if object_id is None:
        return fail(f"Provide a valid {label} id.")

    obj = get_or_none(model, object_id)
    if obj is None:
        return not_found(f"{label} not found.")

    relation = getattr(classroom, field)
    assigned = relation.filter(id=obj.id).exists()

    if request.method == "POST":
        if assigned:
            return fail(f"{obj.name} is already assigned to {classroom.name}.")
        relation.add(obj)
        return ok(f"{obj.name} added to {classroom.name}.")

    if not assigned:
        return not_found(f"{obj.name} is not assigned to {classroom.name}.")

    relation.remove(obj)
    return ok(f"{obj.name} removed from {classroom.name}.")


@require_role("admin")
def classroom_students(request, classroom_id):
    return membership(
        request, classroom_id, Student, "students", "student_id", "Student"
    )


@require_role("admin")
def classroom_teachers(request, classroom_id):
    return membership(
        request, classroom_id, Teacher, "teachers", "teacher_id", "Teacher"
    )


@require_role("admin")
def classroom_subjects(request, classroom_id):
    return membership(
        request, classroom_id, Subject, "subjects", "subject_id", "Subject"
    )


@require_role("admin")
def classroom_teacher_subjects(request, classroom_id, teacher_id):
    classroom = get_or_none(Classroom, classroom_id)
    if classroom is None:
        return not_found("Classroom not found.")

    teacher = get_or_none(Teacher, teacher_id)
    if teacher is None:
        return not_found("Teacher not found.")

    classroom_subjects = [name_row(s) for s in classroom.subjects.all().order_by("name")]
    assigned, available = teaching_for(classroom, teacher, classroom_subjects)

    if request.method == "GET":
        return ok(
            classroom_id=classroom.id,
            classroom_name=classroom.name,
            teacher_id=teacher.id,
            teacher_name=teacher.name,
            count=len(assigned),
            subjects=assigned,
            available_subjects=available,
        )

    if request.method not in ("POST", "DELETE"):
        return method_not_allowed()

    subject_id = read_id(read_body(request), "subject_id")
    if subject_id is None:
        return fail("Provide a valid subject id.")

    subject = get_or_none(Subject, subject_id)
    if subject is None:
        return not_found("Subject not found.")

    if request.method == "POST":
        return assign_subject(classroom, teacher, subject)

    deleted, _ = TeachingAssignment.objects.filter(
        classroom=classroom, teacher=teacher, subject=subject
    ).delete()
    if not deleted:
        return not_found(
            f"{teacher.name} does not teach {subject.name} in {classroom.name}."
        )
    return ok(f"{subject.name} removed from {teacher.name} in {classroom.name}.")


def assign_subject(classroom, teacher, subject):
    if not classroom.subjects.filter(id=subject.id).exists():
        return fail(f"Add {subject.name} to {classroom.name} before assigning it.")
    if not classroom.teachers.filter(id=teacher.id).exists():
        return fail(f"Add {teacher.name} to {classroom.name} before assigning subjects.")

    _, created = TeachingAssignment.objects.get_or_create(
        classroom=classroom, teacher=teacher, subject=subject
    )
    if not created:
        return fail(f"{teacher.name} already teaches {subject.name} in {classroom.name}.")
    return ok(f"{subject.name} assigned to {teacher.name} in {classroom.name}.")


@require_role("admin")
def assignments(request):
    """Every active teacher-subject-classroom link, for the assignment overview."""
    if request.method != "GET":
        return method_not_allowed()
    rows = (
        TeachingAssignment.objects.filter(
            classroom__teachers__id=F("teacher_id"),
            subject__classrooms__id=F("classroom_id"),
        )
        .select_related("classroom", "teacher", "subject")
        .order_by("classroom__name", "subject__name", "teacher__name")
        .distinct()
    )
    return JsonResponse(
        [
            {
                "id": a.id,
                "classroom_id": a.classroom_id,
                "classroom_name": a.classroom.name,
                "teacher_id": a.teacher_id,
                "teacher_name": a.teacher.name,
                "subject_id": a.subject_id,
                "subject_name": a.subject.name,
            }
            for a in rows
        ],
        safe=False,
    )


# ---------------------------------------------------------------- teacher portal


def active_teaching(teacher_id):
    return TeachingAssignment.objects.filter(
        teacher_id=teacher_id,
        classroom__teachers__id=teacher_id,
        subject__classrooms__id=F("classroom_id"),
    )


def own_or_admin(request, role, user_id):
    auth = request.auth
    return auth.is_admin() or (auth.role == role and auth.id == user_id)


@require_role("admin", "teacher")
def teacher_classrooms(request, teacher_id):
    if request.method != "GET":
        return method_not_allowed()
    if not own_or_admin(request, "teacher", teacher_id):
        return forbidden("You can only view your own classes.")
    teacher = get_or_none(Teacher, teacher_id)
    if teacher is None:
        return not_found("Teacher not found.")
    active = active_teaching(teacher_id)
    rooms = Classroom.objects.filter(
        id__in=active.values("classroom_id")
    ).annotate(student_count=Count("students", distinct=True)).order_by("name")
    subject_counts = {}
    for classroom_id in active.values_list("classroom_id", flat=True):
        subject_counts[classroom_id] = subject_counts.get(classroom_id, 0) + 1
    return ok(
        teacher_id=teacher.id,
        teacher_name=teacher.name,
        classrooms=[
            {
                **name_row(c),
                "student_count": c.student_count,
                "subject_count": subject_counts.get(c.id, 0),
            }
            for c in rooms
        ],
    )


@require_role("admin", "teacher")
def teacher_classroom(request, teacher_id, classroom_id):
    if request.method != "GET":
        return method_not_allowed()
    if not own_or_admin(request, "teacher", teacher_id):
        return forbidden("You can only view your own classes.")
    assignments = active_teaching(teacher_id).filter(classroom_id=classroom_id)
    if not assignments.exists():
        return fail("No teaching assignment for this classroom.", 403)
    classroom = Classroom.objects.get(id=classroom_id)
    subjects = Subject.objects.filter(id__in=assignments.values("subject_id")).order_by("name")
    return ok(
        teacher_id=teacher_id,
        classroom_id=classroom.id,
        classroom_name=classroom.name,
        subjects=[name_row(s) for s in subjects],
        students=[person_row(s) for s in classroom.students.order_by("name")],
    )


# ---------------------------------------------------------------- student portal


def student_classrooms(student):
    return list(student.classrooms.all().order_by("name"))


def classroom_scoped_attendance(student, classrooms):
    if student is None or not classrooms:
        return Attendance.objects.none()

    return (
        Attendance.objects.filter(student=student)
        .filter(
            Q(classroom__in=classrooms)
            | Q(classroom__isnull=True, subject__classrooms__in=classrooms)
        )
        .select_related("subject", "teacher", "student", "classroom")
        .distinct()
    )


@require_role("admin", "student")
def student_dashboard(request, student_id):
    if request.method != "GET":
        return method_not_allowed()
    if not own_or_admin(request, "student", student_id):
        return forbidden("You can only view your own dashboard.")

    student = get_or_none(Student, student_id)
    if student is None:
        return not_found("Student not found.")

    classrooms = student_classrooms(student)

    subjects_by_teacher = {}
    assignments = TeachingAssignment.objects.filter(
        classroom__in=classrooms
    ).select_related("subject").order_by("subject__name")
    for a in assignments:
        rows = subjects_by_teacher.setdefault(a.teacher_id, [])
        if all(row["id"] != a.subject_id for row in rows):
            rows.append({"id": a.subject_id, "name": a.subject.name})

    teachers, teacher_ids = [], set()
    subjects, subject_ids = [], set()
    for classroom in classrooms:
        for teacher in classroom.teachers.all().order_by("name"):
            if teacher.id not in teacher_ids:
                teacher_ids.add(teacher.id)
                teachers.append(teacher)
        for subject in classroom.subjects.all().order_by("name"):
            if subject.id not in subject_ids:
                subject_ids.add(subject.id)
                subjects.append(subject)

    records = classroom_scoped_attendance(student, classrooms).order_by("date", "id")

    return ok(
        student=person_row(student),
        classrooms=[name_row(c) for c in classrooms],
        classroom=name_row(classrooms[0]) if len(classrooms) == 1 else None,
        teachers=[
            {**person_row(t), "subjects": subjects_by_teacher.get(t.id, [])}
            for t in teachers
        ],
        subjects=[name_row(s) for s in subjects],
        records=[attendance_row(a) for a in records],
    )


# ---------------------------------------------------------------- attendance


def apply_record_filters(rows, params):
    """Narrow attendance by subject, classroom, exact date or a date range."""
    for key in ("date", "from_date", "to_date"):
        if params.get(key) and read_date(params.get(key)) is None:
            return None, f"Use YYYY-MM-DD for {key.replace('_', ' ')}."
    if params.get("subject_id"):
        rows = rows.filter(subject_id=params["subject_id"])
    if params.get("classroom_id"):
        rows = rows.filter(classroom_id=params["classroom_id"])
    if params.get("date"):
        rows = rows.filter(date=read_date(params["date"]))
    if params.get("from_date"):
        rows = rows.filter(date__gte=read_date(params["from_date"]))
    if params.get("to_date"):
        rows = rows.filter(date__lte=read_date(params["to_date"]))
    return rows, None


def teacher_scoped(rows, teacher_id):
    assignments = active_teaching(teacher_id).filter(
        classroom_id=OuterRef("classroom_id"), subject_id=OuterRef("subject_id")
    )
    enrolled = Student.objects.filter(
        id=OuterRef("student_id"), classrooms__id=OuterRef("classroom_id")
    )
    return rows.filter(teacher_id=teacher_id).filter(Exists(assignments), Exists(enrolled))


def list_records(request):
    params = request.GET
    auth = request.auth
    base = Attendance.objects.select_related("subject", "teacher", "student", "classroom")

    if auth.role == "student":
        rows = classroom_scoped_attendance(auth.user, student_classrooms(auth.user))
    elif auth.role == "teacher":
        rows = teacher_scoped(base, auth.id)
    else:
        teacher = params.get("teacher_id")
        student = params.get("student_id")
        if student and not params.get("classroom_id"):
            student_row = get_or_none(Student, student)
            rows = classroom_scoped_attendance(
                student_row, student_classrooms(student_row) if student_row else []
            )
        else:
            rows = base
        if teacher:
            teacher_row = get_or_none(Teacher, teacher)
            if teacher_row is None:
                return not_found("Teacher not found.")
            rows = teacher_scoped(rows, teacher_row.id)
        if student:
            rows = rows.filter(student_id=student)

    rows, error = apply_record_filters(rows, params)
    if error:
        return fail(error)
    rows = rows.order_by("-date", "-id")
    return JsonResponse([attendance_row(a) for a in rows], safe=False)


def save_records(request):
    """Save one class's attendance for a subject and day.

    Accepts either {"records": [{"student_id", "present"}, ...]} or a single
    {"student_id", "present"}. Marking the same student, subject, classroom
    and date again updates the existing record instead of duplicating it.
    """
    if request.auth.role != "teacher":
        return forbidden("Only teachers can record attendance.")
    teacher_id = request.auth.id
    data = read_body(request)

    claimed = data.get("teacher_id")
    if claimed not in (None, "") and read_id(data, "teacher_id") != teacher_id:
        return forbidden("You can only record attendance under your own account.")

    classroom_id = read_id(data, "classroom_id")
    subject_id = read_id(data, "subject_id")
    if None in (classroom_id, subject_id):
        return fail("Choose a classroom and a subject.")

    if not active_teaching(teacher_id).filter(
        classroom_id=classroom_id, subject_id=subject_id
    ).exists():
        return forbidden("You are not assigned to teach this subject in this classroom.")

    date = read_date(data.get("date"))
    if date is None:
        return fail("Provide a valid date.")
    if date > timezone.localdate():
        return fail("Attendance cannot be recorded for a future date.")

    entries = data.get("records")
    if entries is None:
        entries = [{"student_id": data.get("student_id"), "present": data.get("present")}]
    if not isinstance(entries, list) or not entries:
        return fail("Provide at least one attendance record.")

    marks = {}
    for entry in entries:
        if not isinstance(entry, dict):
            return fail("Each record needs a student and a status.")
        student_id = read_id(entry, "student_id")
        if student_id is None or not isinstance(entry.get("present"), bool):
            return fail("Each record needs a student and a present/absent status.")
        if student_id in marks:
            return fail("A student appears more than once in this sheet.")
        marks[student_id] = entry["present"]

    enrolled = set(
        Student.objects.filter(
            id__in=marks.keys(), classrooms__id=classroom_id
        ).values_list("id", flat=True)
    )
    if enrolled != set(marks):
        return forbidden("Student is not enrolled in the selected classroom.")

    created = updated = 0
    with transaction.atomic():
        for student_id, present in marks.items():
            _, was_created = Attendance.objects.update_or_create(
                student_id=student_id,
                subject_id=subject_id,
                classroom_id=classroom_id,
                date=date,
                defaults={"teacher_id": teacher_id, "present": present, "method": "manual"},
            )
            if was_created:
                created += 1
            else:
                updated += 1

    count = created + updated
    noun = "student" if count == 1 else "students"
    return ok(f"Attendance saved for {count} {noun}.", created=created, updated=updated)


@require_role()
def records(request):
    if request.method == "GET":
        return list_records(request)
    if request.method == "POST":
        return save_records(request)
    return method_not_allowed()


# ---------------------------------------------------------------- notices


AUDIENCE_FOR_ROLE = {"student": "Students", "teacher": "Teachers"}


def notice_row(notice):
    return {
        "id": notice.id,
        "title": notice.title,
        "message": notice.message,
        "audience": notice.audience,
        "photo": notice.photo,
        "published": notice.published,
        "date": timezone.localtime(notice.created_at).date().isoformat(),
        "created_at": notice.created_at.isoformat(),
    }


def notice_fields(data, partial):
    """Validate notice input, returning (fields, error)."""
    fields = {}
    if not partial or "title" in data:
        title = (data.get("title") or "").strip()
        if not title:
            return None, "Add a title for the notice."
        if len(title) > 200:
            return None, "Keep the title under 200 characters."
        fields["title"] = title
    if not partial or "message" in data:
        fields["message"] = (data.get("message") or "").strip()
    if not partial or "audience" in data:
        audience = data.get("audience") or "Everyone"
        if audience not in Notice.AUDIENCES:
            return None, "Choose Everyone, Students or Teachers as the audience."
        fields["audience"] = audience
    if not partial or "photo" in data:
        photo = data.get("photo") or ""
        if photo and not str(photo).startswith("data:image/"):
            return None, "Attach the photo as an image."
        if len(photo) > MAX_NOTICE_PHOTO_CHARS:
            return None, "Choose a photo under 2 MB."
        fields["photo"] = photo
    if not partial or "published" in data:
        published = data.get("published", True)
        if not isinstance(published, bool):
            return None, "Published must be true or false."
        fields["published"] = published
    return fields, None


@require_role()
def notices(request):
    auth = request.auth
    if request.method == "GET":
        rows = Notice.objects.all()
        if not auth.is_admin():
            rows = rows.filter(
                published=True,
                audience__in=["Everyone", AUDIENCE_FOR_ROLE.get(auth.role, "")],
            )
        return JsonResponse([notice_row(n) for n in rows], safe=False)

    if request.method == "POST":
        if not auth.is_admin():
            return forbidden("Only admins can publish notices.")
        fields, error = notice_fields(read_body(request), partial=False)
        if error:
            return fail(error)
        notice = Notice.objects.create(**fields)
        return ok("Notice published." if notice.published else "Notice saved.", notice=notice_row(notice))

    return method_not_allowed()


@require_role("admin")
def notice_detail(request, notice_id):
    notice = get_or_none(Notice, notice_id)
    if notice is None:
        return not_found("Notice not found.")

    if request.method == "PUT":
        fields, error = notice_fields(read_body(request), partial=True)
        if error:
            return fail(error)
        for key, value in fields.items():
            setattr(notice, key, value)
        notice.save()
        return ok("Notice updated.", notice=notice_row(notice))

    if request.method == "DELETE":
        notice.delete()
        return ok("Notice deleted.")

    return method_not_allowed()
