from django.urls import path
from . import views

urlpatterns = [
    # sessions
    path("login/", views.login),
    path("logout/", views.logout),
    path("me/", views.me),
    path("me/password/", views.change_password),

    # admin: people, subjects and classrooms
    path("students/", views.students),
    path("students/<int:student_id>/dashboard/", views.student_dashboard),
    path("teachers/", views.teachers),
    path("teachers/<int:teacher_id>/classrooms/", views.teacher_classrooms),
    path("teachers/<int:teacher_id>/classrooms/<int:classroom_id>/", views.teacher_classroom),
    path(
        "classrooms/<int:classroom_id>/teachers/<int:teacher_id>/subjects/",
        views.classroom_teacher_subjects,
    ),
    path("subjects/", views.subjects),
    path("classrooms/", views.classrooms),
    path("classrooms/<int:classroom_id>/", views.classroom_detail),
    path("classrooms/<int:classroom_id>/students/", views.classroom_students),
    path("classrooms/<int:classroom_id>/teachers/", views.classroom_teachers),
    path("classrooms/<int:classroom_id>/subjects/", views.classroom_subjects),
    path("assignments/", views.assignments),

    # attendance and notices
    path("attendance/", views.records),
    path("notices/", views.notices),
    path("notices/<int:notice_id>/", views.notice_detail),
]
