import django.db.models.deletion
from django.contrib.auth.hashers import identify_hasher, make_password
from django.db import migrations, models


def remove_duplicate_attendance(apps, schema_editor):
    """Keep only the newest mark per student, subject, classroom and day."""
    Attendance = apps.get_model("attendance", "Attendance")
    seen = set()
    stale = []
    rows = Attendance.objects.order_by("-id").values_list(
        "id", "student_id", "subject_id", "classroom_id", "date"
    )
    for row_id, student_id, subject_id, classroom_id, date in rows.iterator():
        if classroom_id is None:
            continue  # NULL classrooms never collide under the constraint
        key = (student_id, subject_id, classroom_id, date)
        if key in seen:
            stale.append(row_id)
        else:
            seen.add(key)
    for start in range(0, len(stale), 500):
        Attendance.objects.filter(id__in=stale[start:start + 500]).delete()


def hash_plain_passwords(apps, schema_editor):
    for name in ("Admin", "Teacher", "Student"):
        model = apps.get_model("attendance", name)
        for user in model.objects.all().only("id", "password"):
            try:
                identify_hasher(user.password)
                continue  # already hashed
            except (ValueError, TypeError):
                pass
            if user.password:
                model.objects.filter(id=user.id).update(password=make_password(user.password))


class Migration(migrations.Migration):

    dependencies = [
        ("attendance", "0010_teaching_assignments"),
    ]

    operations = [
        migrations.CreateModel(
            name="AuthToken",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.CharField(max_length=64, unique=True)),
                ("user_type", models.CharField(max_length=10)),
                ("user_id", models.BigIntegerField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "indexes": [models.Index(fields=["user_type", "user_id"], name="attendance__user_ty_562518_idx")],
            },
        ),
        migrations.CreateModel(
            name="Notice",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("title", models.CharField(max_length=200)),
                ("message", models.TextField(blank=True, default="")),
                ("audience", models.CharField(default="Everyone", max_length=20)),
                ("photo", models.TextField(blank=True, default="")),
                ("published", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["-created_at", "-id"],
            },
        ),
        migrations.AlterField(
            model_name="admin",
            name="password",
            field=models.CharField(max_length=128),
        ),
        migrations.AlterField(
            model_name="student",
            name="password",
            field=models.CharField(max_length=128),
        ),
        migrations.AlterField(
            model_name="teacher",
            name="password",
            field=models.CharField(max_length=128),
        ),
        migrations.RunPython(hash_plain_passwords, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="attendance",
            name="teacher",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to="attendance.teacher"),
        ),
        migrations.RunPython(remove_duplicate_attendance, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="attendance",
            constraint=models.UniqueConstraint(fields=("student", "subject", "classroom", "date"), name="unique_attendance_per_day"),
        ),
    ]
