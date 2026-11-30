from django.contrib import admin

from .models import Alert, Assignment, AuditLog, Fault, Kit, PointEntry, RuleSettings, Violation, Worker

for m in (Kit, Worker, Assignment, Alert, Fault, Violation, PointEntry, RuleSettings, AuditLog):
    admin.site.register(m)
