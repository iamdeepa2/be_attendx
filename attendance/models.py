from django.db import models


class Student(models.Model):
    college_id = models.PositiveIntegerField(unique=True)
    name = models.CharField(max_length=100)
    email = models.EmailField(unique=True)
    phone = models.CharField(max_length=15, default="")
    password = models.CharField(max_length=128)

class Teacher(models.Model):
    name = models.CharField(max_length=100)
    email = models.EmailField(unique=True)
    phone = models.CharField(max_length=15, default="")
    password = models.CharField(max_length=128)


class Admin(models.Model):
    name = models.CharField(max_length=100)
    email = models.EmailField(unique=True)
    password = models.CharField(max_length=128)


class Subject(models.Model):
    name = models.CharField(max_length=100)


class Classroom(models.Model):
    name = models.CharField(max_length=100)
    students = models.ManyToManyField(Student, blank=True, related_name="classrooms")
    teachers = models.ManyToManyField(Teacher, blank=True, related_name="classrooms")
    subjects = models.ManyToManyField(Subject, blank=True, related_name="classrooms")


class TeachingAssignment(models.Model):

    classroom = models.ForeignKey(
        Classroom, on_delete=models.CASCADE, related_name="teaching_assignments"
    )
    teacher = models.ForeignKey(
        Teacher, on_delete=models.CASCADE, related_name="teaching_assignments"
    )
    subject = models.ForeignKey(
        Subject, on_delete=models.CASCADE, related_name="teaching_assignments"
    )

    class Meta:
        unique_together = [("classroom", "teacher", "subject")]
        ordering = ["teacher__name", "subject__name"]


class Attendance(models.Model):
    # Removing a teacher keeps the attendance they recorded.
    teacher = models.ForeignKey(
        Teacher,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )
    student = models.ForeignKey(Student, on_delete=models.CASCADE)
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE)
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance"
    )
    date = models.DateField()
    present = models.BooleanField()
    method = models.CharField(max_length=10, default="manual")
    session_id = models.BigIntegerField(null=True, blank=True)

    class Meta:
        # One mark per student, subject, classroom and day: re-marking updates it.
        constraints = [
            models.UniqueConstraint(
                fields=["student", "subject", "classroom", "date"],
                name="unique_attendance_per_day",
            )
        ]


class AuthToken(models.Model):
    """A bearer token issued at sign-in for an admin, teacher or student."""

    key = models.CharField(max_length=64, unique=True)
    user_type = models.CharField(max_length=10)
    user_id = models.BigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user_type", "user_id"])]


class Notice(models.Model):
    AUDIENCES = ("Everyone", "Students", "Teachers")

    title = models.CharField(max_length=200)
    message = models.TextField(blank=True, default="")
    audience = models.CharField(max_length=20, default="Everyone")
    # An optional image stored as a data: URL (validated to stay under ~2 MB).
    photo = models.TextField(blank=True, default="")
    published = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
