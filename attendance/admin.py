from django.contrib import admin
from .models import (
    Admin,
    Attendance,
    Classroom,
    Notice,
    Student,
    Subject,
    Teacher,
    TeachingAssignment,
)

admin.site.register(Student)
admin.site.register(Teacher)
admin.site.register(Admin)
admin.site.register(Subject)
admin.site.register(Classroom)
admin.site.register(TeachingAssignment)
admin.site.register(Attendance)
admin.site.register(Notice)
