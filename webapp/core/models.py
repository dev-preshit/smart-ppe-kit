"""Data model of the Smart PPE web app (S8 demo).

Kit = one vest = one hub (vest_id) + nodes 1..5. The hub posts uplink messages (protocol spec 10) with the kit's own
token. Worker = a person who wears a kit (no login). Assignment = a kit given to a worker for a shift.
Violation = a compliance mistake: while the kit is assigned, at least one node is NOT_WORN (no sensor fault) for at
least RuleSettings.violation_threshold_s. PointEntry = warning (0 points), penalty (negative, pending until a manager
confirms or waives it) or reward (positive, for a fully compliant shift).
"""
from django.conf import settings
from django.db import models

ROLES = {1: "LEFT_BOOT", 2: "RIGHT_BOOT", 3: "LEFT_GLOVE", 4: "RIGHT_GLOVE", 5: "HELMET"}   # spec 3.2


class Kit(models.Model):
    STATUS = [("spare", "spare"), ("in_use", "in use"), ("maintenance", "maintenance"), ("retired", "retired")]
    vest_id = models.PositiveSmallIntegerField(unique=True)                 # 1..254 (spec 10)
    label = models.CharField(max_length=60, blank=True)
    site = models.CharField(max_length=60, blank=True)
    token_hash = models.CharField(max_length=64, unique=True)               # sha256 of the hub token; the token is shown once
    token_hint = models.CharField(max_length=8, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="spare")
    created = models.DateTimeField(auto_now_add=True)
    # hub state (from its messages)
    epoch = models.PositiveIntegerField(default=0)                          # gateway boot epoch (spec 10.2)
    epoch_max_seq = models.BigIntegerField(default=-1)
    boot_detail = models.JSONField(null=True, blank=True)
    boot_event = models.DateTimeField(null=True, blank=True)
    fw = models.CharField(max_length=80, blank=True)
    reset_reason = models.CharField(max_length=40, blank=True)
    last_message = models.DateTimeField(null=True, blank=True)
    last_status = models.DateTimeField(null=True, blank=True)               # arrival of the newest HUB_STATUS
    compliance = models.CharField(max_length=16, default="UNKNOWN")
    compliance_epoch = models.PositiveIntegerField(default=0)
    compliance_seq = models.BigIntegerField(default=-1)

    class Meta:
        ordering = ["vest_id"]

    def __str__(self):
        return "vest %d" % self.vest_id


class NodeState(models.Model):
    kit = models.ForeignKey(Kit, on_delete=models.CASCADE, related_name="nodes")
    node_id = models.PositiveSmallIntegerField()
    state = models.CharField(max_length=10, default="UNKNOWN")
    battery = models.PositiveSmallIntegerField(null=True)                   # 255 = n/a
    flags = models.PositiveSmallIntegerField(null=True)
    last_seen = models.DateTimeField(null=True)
    anomaly = models.BooleanField(default=False)                            # open COUNTER_ANOMALY
    order_epoch = models.PositiveIntegerField(default=0)
    order_seq = models.BigIntegerField(default=-1)

    class Meta:
        unique_together = [("kit", "node_id")]
        ordering = ["kit__vest_id", "node_id"]

    @property
    def low_batt(self):
        return None if self.flags is None else bool(self.flags & 0x08)     # LOW_BATT, spec 3.1

    @property
    def sensor_fault(self):
        return bool((self.flags or 0) & 0x04)


class Message(models.Model):
    """Every uplink message the server stored (duplicates are not stored). The history is this table."""
    kit = models.ForeignKey(Kit, on_delete=models.CASCADE, related_name="messages")
    epoch = models.PositiveIntegerField()
    hub_seq = models.BigIntegerField()
    msg_type = models.CharField(max_length=20)
    node_id = models.PositiveSmallIntegerField(null=True)
    state = models.CharField(max_length=16, blank=True)
    arrival = models.DateTimeField()
    event_time = models.DateTimeField(db_index=True)                        # arrival - age_ms (FR-61)
    valid = models.BooleanField(default=True)                               # schema check
    raw = models.JSONField()

    class Meta:
        unique_together = [("kit", "epoch", "hub_seq")]


class Alert(models.Model):
    kit = models.ForeignKey(Kit, on_delete=models.CASCADE, related_name="alerts")
    key = models.CharField(max_length=24)                                    # NOT_WORN:3, OFFLINE:4, COUNTER_ANOMALY:2, HUB_SILENT
    raised = models.DateTimeField()
    cleared = models.DateTimeField(null=True, blank=True)
    ack_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    ack_at = models.DateTimeField(null=True, blank=True)
    ack_note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-raised"]


class Fault(models.Model):
    """Equipment faults: never counted against the worker."""
    kit = models.ForeignKey(Kit, on_delete=models.CASCADE, related_name="faults")
    node_id = models.PositiveSmallIntegerField(null=True)
    kind = models.CharField(max_length=30)                                   # OFFLINE, SENSOR_FAULT, HUB_FAULT:<code>, ...
    time = models.DateTimeField()
    detail = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-time"]


class Worker(models.Model):
    employee_id = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=80)
    site = models.CharField(max_length=60, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return "%s (%s)" % (self.name, self.employee_id)


class Assignment(models.Model):
    kit = models.ForeignKey(Kit, on_delete=models.PROTECT, related_name="assignments")
    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name="assignments")
    start = models.DateTimeField()
    end = models.DateTimeField(null=True, blank=True)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-start"]


class Violation(models.Model):
    kit = models.ForeignKey(Kit, on_delete=models.PROTECT, related_name="violations")
    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name="violations")
    assignment = models.ForeignKey(Assignment, on_delete=models.PROTECT, related_name="violations")
    nodes = models.JSONField(default=list)                                   # node ids that were NOT_WORN
    start = models.DateTimeField()
    end = models.DateTimeField(null=True, blank=True)
    counted = models.BooleanField(default=False)                             # lasted >= threshold
    waived = models.BooleanField(default=False)                              # manager: not the worker's fault

    class Meta:
        ordering = ["-start"]

    @property
    def duration_s(self):
        return None if self.end is None else (self.end - self.start).total_seconds()


class PointEntry(models.Model):
    KIND = [("warning", "warning"), ("penalty", "penalty"), ("reward", "reward")]
    STATUS = [("auto", "auto"), ("pending", "pending"), ("confirmed", "confirmed"), ("waived", "waived")]
    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name="points")
    kind = models.CharField(max_length=10, choices=KIND)
    points = models.IntegerField()
    status = models.CharField(max_length=10, choices=STATUS)
    violation = models.ForeignKey(Violation, null=True, blank=True, on_delete=models.PROTECT, related_name="entries")
    assignment = models.ForeignKey(Assignment, null=True, blank=True, on_delete=models.PROTECT, related_name="entries")
    reason = models.CharField(max_length=200)
    created = models.DateTimeField()
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-created"]


class RuleSettings(models.Model):
    """One row (pk=1). Admin page."""
    warn_count = models.PositiveSmallIntegerField(default=3)                 # mistakes 1..warn_count = warnings
    penalty_points = models.PositiveSmallIntegerField(default=10)
    reward_points = models.PositiveSmallIntegerField(default=5)
    violation_threshold_s = models.PositiveIntegerField(default=60)
    reward_min_minutes = models.PositiveIntegerField(default=60)            # a shift shorter than this earns no reward

    @classmethod
    def get(cls):
        return cls.objects.get_or_create(pk=1)[0]


class AuditLog(models.Model):
    time = models.DateTimeField(auto_now_add=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=40)
    detail = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-time"]
