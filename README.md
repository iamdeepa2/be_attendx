# AttendX — Backend

Django API for AttendX. MySQL in production; SQLite for quick local work.

```bash
pip install -r requirements.txt
cp .env.example .env            # set DB_ENGINE=sqlite to skip MySQL locally
python manage.py migrate
python manage.py createadmin --email admin@college.edu --name "Admin"   # prompts for a password
python manage.py runserver
python manage.py test attendance
```

## Authentication

`POST /login/` with `{email, password, user_type}` (`admin`, `teacher` or `student`) returns a
`token`. Send it as `Authorization: Bearer <token>` on every other request. Passwords are
stored hashed; any legacy plain-text password is hashed by migration `0011` and on sign-in.

| Endpoint | Who | Purpose |
| --- | --- | --- |
| `GET /me/`, `POST /logout/`, `POST /me/password/` | any | session and password |
| `/students/`, `/teachers/`, `/subjects/`, `/classrooms/` | admin | list / create / update / delete |
| `/classrooms/<id>/` and `/classrooms/<id>/{students,teachers,subjects}/` | admin | classroom membership |
| `/classrooms/<id>/teachers/<id>/subjects/` | admin | assign a subject to a teacher in a classroom |
| `GET /assignments/` | admin | every active teacher–subject–classroom link |
| `GET /teachers/<id>/classrooms/[<id>/]` | admin, that teacher | classes, subjects and students to mark |
| `GET /students/<id>/dashboard/` | admin, that student | student dashboard |
| `GET /attendance/` | any (scoped) | filters: `date`, `from_date`, `to_date`, `classroom_id`, `subject_id`, admin also `teacher_id`, `student_id` |
| `POST /attendance/` | teacher | save a sheet: `{classroom_id, subject_id, date, records: [{student_id, present}]}` |
| `/notices/`, `/notices/<id>/` | read: any (by audience) · write: admin | notice board |

Attendance is unique per student, subject, classroom and date: saving again updates the
record. Teachers may only record subjects assigned to them, for enrolled students, and not
for future dates. Deleting a teacher keeps the attendance they recorded; deleting a student
or a subject deletes its attendance.
