"""End-to-end checks for the admin -> teacher -> student flow and role boundaries."""

import json
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from .auth import is_hashed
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
from .testutils import sign_in, sign_out


class FlowTestCase(TestCase):

    def setUp(self):
        self.admin = sign_in(self)

    def send(self, method, path, body=None):
        if method == "get":
            return self.client.get(path)
        return getattr(self.client, method)(
            path, json.dumps(body or {}), content_type="application/json"
        )

    def body(self, response):
        return json.loads(response.content)


class AdminSetupToStudentViewTests(FlowTestCase):
    """The whole flow, driven only through the API."""

    def test_full_flow(self):
        room = self.body(self.send("post", "/classrooms/", {"name": "BCA 1st Sem"}))["id"]
        subject = self.body(self.send("post", "/subjects/", {"name": "Maths", "classroom_id": room}))["id"]
        teacher = self.body(self.send("post", "/teachers/", {
            "name": "Rahul", "email": "rahul@x.test", "password": "secret1", "classroom_id": room,
        }))["id"]
        students = [
            self.body(self.send("post", "/students/", {
                "name": f"S{i}", "email": f"s{i}@x.test", "password": "secret1", "classroom_id": room,
            }))["id"]
            for i in range(3)
        ]
        self.assertTrue(is_hashed(Teacher.objects.get(id=teacher).password))

        assigned = self.send("post", f"/classrooms/{room}/teachers/{teacher}/subjects/", {"subject_id": subject})
        self.assertEqual(assigned.status_code, 200)
        overview = self.body(self.send("get", "/assignments/"))
        self.assertEqual([(a["teacher_id"], a["subject_id"]) for a in overview], [(teacher, subject)])
        self.assertEqual(self.body(self.send("get", "/classrooms/"))[0]["assignment_count"], 1)

        # Teacher signs in with the password the admin set.
        sign_out(self)
        login = self.body(self.send("post", "/login/", {
            "email": "rahul@x.test", "password": "secret1", "user_type": "teacher",
        }))
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {login['token']}"
        rooms = self.body(self.send("get", f"/teachers/{teacher}/classrooms/"))["classrooms"]
        self.assertEqual(rooms[0]["student_count"], 3)
        self.assertEqual(rooms[0]["subject_count"], 1)

        today = timezone.localdate().isoformat()
        sheet = {
            "classroom_id": room, "subject_id": subject, "date": today,
            "records": [{"student_id": s, "present": s != students[0]} for s in students],
        }
        saved = self.body(self.send("post", "/attendance/", sheet))
        self.assertEqual((saved["created"], saved["updated"]), (3, 0))

        # Re-marking the same day corrects the sheet instead of duplicating it.
        sheet["records"][0]["present"] = True
        saved = self.body(self.send("post", "/attendance/", sheet))
        self.assertEqual((saved["created"], saved["updated"]), (0, 3))
        self.assertEqual(Attendance.objects.count(), 3)
        self.assertTrue(all(Attendance.objects.values_list("present", flat=True)))

        # The student sees their own record.
        student = Student.objects.get(id=students[0])
        sign_in(self, student)
        dashboard = self.body(self.send("get", f"/students/{student.id}/dashboard/"))
        self.assertEqual(len(dashboard["records"]), 1)
        self.assertEqual(dashboard["records"][0]["classroom_name"], "BCA 1st Sem")
        self.assertEqual(dashboard["teachers"][0]["subjects"], [{"id": subject, "name": "Maths"}])


class RoleBoundaryTests(FlowTestCase):

    def setUp(self):
        super().setUp()
        self.room = Classroom.objects.create(name="Room")
        self.subject = Subject.objects.create(name="Physics")
        self.teacher = Teacher.objects.create(name="T", email="t@x.test", password="x")
        self.other_teacher = Teacher.objects.create(name="T2", email="t2@x.test", password="x")
        self.student = Student.objects.create(name="S", email="s@x.test", password="x")
        self.other_student = Student.objects.create(name="S2", email="s2@x.test", password="x")
        self.room.students.add(self.student, self.other_student)
        self.room.teachers.add(self.teacher)
        self.room.subjects.add(self.subject)
        TeachingAssignment.objects.create(classroom=self.room, teacher=self.teacher, subject=self.subject)
        for student in (self.student, self.other_student):
            Attendance.objects.create(
                teacher=self.teacher, student=student, subject=self.subject,
                classroom=self.room, date="2026-01-05", present=True,
            )

    def test_admin_endpoints_reject_teachers_and_students(self):
        for user in (self.teacher, self.student):
            sign_in(self, user)
            for path in ("/students/", "/teachers/", "/subjects/", "/classrooms/",
                         f"/classrooms/{self.room.id}/", "/assignments/"):
                with self.subTest(user=user.name, path=path):
                    self.assertEqual(self.send("get", path).status_code, 403)

    def test_teacher_only_sees_their_own_classes(self):
        sign_in(self, self.other_teacher)
        self.assertEqual(self.send("get", f"/teachers/{self.teacher.id}/classrooms/").status_code, 403)
        self.assertEqual(
            self.send("get", f"/teachers/{self.teacher.id}/classrooms/{self.room.id}/").status_code, 403
        )
        # and cannot read another teacher's attendance by asking for it
        rows = self.body(self.send("get", f"/attendance/?teacher_id={self.teacher.id}"))
        self.assertEqual(rows, [])

    def test_student_only_sees_their_own_records(self):
        sign_in(self, self.student)
        self.assertEqual(
            self.send("get", f"/students/{self.other_student.id}/dashboard/").status_code, 403
        )
        rows = self.body(self.send("get", f"/attendance/?student_id={self.other_student.id}"))
        self.assertEqual({r["student_id"] for r in rows}, {self.student.id})

    def test_only_teachers_can_record_attendance(self):
        payload = {
            "classroom_id": self.room.id, "subject_id": self.subject.id,
            "student_id": self.student.id, "date": "2026-01-06", "present": True,
        }
        for user in (None, self.student):
            if user:
                sign_in(self, user)
            self.assertEqual(self.send("post", "/attendance/", payload).status_code, 403)

    def test_teacher_cannot_record_under_another_teacher(self):
        sign_in(self, self.teacher)
        response = self.send("post", "/attendance/", {
            "teacher_id": self.other_teacher.id, "classroom_id": self.room.id,
            "subject_id": self.subject.id, "student_id": self.student.id,
            "date": "2026-01-06", "present": True,
        })
        self.assertEqual(response.status_code, 403)

    def test_future_dates_and_bad_sheets_are_rejected(self):
        sign_in(self, self.teacher)
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        base = {"classroom_id": self.room.id, "subject_id": self.subject.id}
        cases = [
            {**base, "date": tomorrow, "records": [{"student_id": self.student.id, "present": True}]},
            {**base, "date": "2026-01-06", "records": []},
            {**base, "date": "2026-01-06", "records": [
                {"student_id": self.student.id, "present": True},
                {"student_id": self.student.id, "present": False},
            ]},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                self.assertEqual(self.send("post", "/attendance/", payload).status_code, 400)

    def test_one_unenrolled_student_rejects_the_whole_sheet(self):
        outsider = Student.objects.create(name="Out", email="out@x.test", password="x")
        sign_in(self, self.teacher)
        response = self.send("post", "/attendance/", {
            "classroom_id": self.room.id, "subject_id": self.subject.id, "date": "2026-01-07",
            "records": [
                {"student_id": self.student.id, "present": True},
                {"student_id": outsider.id, "present": True},
            ],
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Attendance.objects.filter(date="2026-01-07").exists())

    def test_date_range_filters(self):
        Attendance.objects.create(
            teacher=self.teacher, student=self.student, subject=self.subject,
            classroom=self.room, date="2026-02-10", present=False,
        )
        rows = self.body(self.send("get", "/attendance/?from_date=2026-02-01&to_date=2026-02-28"))
        self.assertEqual([r["date"] for r in rows], ["2026-02-10"])
        self.assertEqual(self.send("get", "/attendance/?from_date=nope").status_code, 400)

    def test_deleting_a_teacher_keeps_their_attendance_and_ends_sessions(self):
        sign_in(self, self.teacher)
        sign_in(self)
        self.assertTrue(AuthToken.objects.filter(user_type="teacher", user_id=self.teacher.id).exists())
        self.assertEqual(self.send("delete", "/teachers/", {"id": self.teacher.id}).status_code, 200)
        self.assertEqual(Attendance.objects.count(), 2)
        self.assertIsNone(Attendance.objects.first().teacher_id)
        self.assertFalse(AuthToken.objects.filter(user_type="teacher", user_id=self.teacher.id).exists())

    def test_contact_validation(self):
        for body in (
            {"name": "A", "email": "not-an-email", "password": "secret1"},
            {"name": "A", "email": "a@x.test", "password": "123"},
            {"name": "A", "email": "a@x.test"},
        ):
            with self.subTest(body=body):
                self.assertEqual(self.send("post", "/students/", body).status_code, 400)


class NoticeTests(FlowTestCase):

    def setUp(self):
        super().setUp()
        self.teacher = Teacher.objects.create(name="T", email="t@x.test", password="x")
        self.student = Student.objects.create(name="S", email="s@x.test", password="x")
        for title, audience, published in (
            ("All", "Everyone", True),
            ("Students only", "Students", True),
            ("Teachers only", "Teachers", True),
            ("Draft", "Everyone", False),
        ):
            Notice.objects.create(title=title, audience=audience, published=published)

    def titles(self):
        return sorted(n["title"] for n in self.body(self.send("get", "/notices/")))

    def test_each_role_sees_its_audience(self):
        self.assertEqual(self.titles(), ["All", "Draft", "Students only", "Teachers only"])
        sign_in(self, self.student)
        self.assertEqual(self.titles(), ["All", "Students only"])
        sign_in(self, self.teacher)
        self.assertEqual(self.titles(), ["All", "Teachers only"])

    def test_admin_publishes_hides_and_deletes(self):
        created = self.send("post", "/notices/", {"title": "Holiday", "audience": "Students", "message": "Off"})
        self.assertEqual(created.status_code, 200)
        notice_id = self.body(created)["notice"]["id"]

        hidden = self.send("put", f"/notices/{notice_id}/", {"published": False})
        self.assertFalse(self.body(hidden)["notice"]["published"])
        self.assertEqual(Notice.objects.get(id=notice_id).title, "Holiday")

        self.assertEqual(self.send("delete", f"/notices/{notice_id}/").status_code, 200)
        self.assertFalse(Notice.objects.filter(id=notice_id).exists())

    def test_notice_validation_and_permissions(self):
        self.assertEqual(self.send("post", "/notices/", {"title": ""}).status_code, 400)
        self.assertEqual(self.send("post", "/notices/", {"title": "x", "audience": "Aliens"}).status_code, 400)
        self.assertEqual(self.send("post", "/notices/", {"title": "x", "photo": "http://evil"}).status_code, 400)
        sign_in(self, self.teacher)
        self.assertEqual(self.send("post", "/notices/", {"title": "x"}).status_code, 403)
        self.assertEqual(self.send("delete", f"/notices/{Notice.objects.first().id}/").status_code, 403)


class PasswordChangeTests(FlowTestCase):

    def test_change_password_and_other_sessions_end(self):
        student = Student.objects.create(name="S", email="s@x.test", password="oldpass")
        sign_in(self, student)
        other_device = AuthToken.objects.get(user_type="student", user_id=student.id).key
        sign_in(self, student)

        wrong = self.send("post", "/me/password/", {"current_password": "nope", "new_password": "newpass1"})
        self.assertEqual(wrong.status_code, 400)
        short = self.send("post", "/me/password/", {"current_password": "oldpass", "new_password": "1"})
        self.assertEqual(short.status_code, 400)

        changed = self.send("post", "/me/password/", {"current_password": "oldpass", "new_password": "newpass1"})
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(self.send("get", "/me/").status_code, 200)
        self.assertEqual(
            self.client.get("/me/", HTTP_AUTHORIZATION=f"Bearer {other_device}").status_code, 401
        )

        sign_out(self)
        login = self.send("post", "/login/", {"email": "s@x.test", "password": "newpass1", "user_type": "student"})
        self.assertEqual(login.status_code, 200)
