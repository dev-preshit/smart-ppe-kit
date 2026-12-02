"""Demo data: roles, one user per role (random passwords), 3 kits (random tokens), 6 fictional workers, 2 kits assigned.

Passwords and tokens are written only to the runtime folder outside the repo (settings.VAR_DIR, default
%LOCALAPPDATA%/SmartPPE/webapp): demo_users.txt, demo_tokens.json. Re-running
keeps what exists. Demo rule settings make things happen fast: a mistake counts after 30 s, reward after 2 min.
"""
import json
import secrets

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand

from core import engine
from core.models import Kit, RuleSettings, Worker

WORKERS = [("E101", "Asha Patil"), ("E102", "Ravi Kumar"), ("E103", "Meera Joshi"), ("E104", "Sanjay Rao"),
           ("E105", "Neha Shah"), ("E106", "Imran Khan")]


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **opts):
        var = settings.VAR_DIR
        users_file, tokens_file = var / "demo_users.txt", var / "demo_tokens.json"
        lines = []
        for role in ("admin", "manager", "authority"):
            g = Group.objects.get_or_create(name=role)[0]
            if User.objects.filter(username=role).exists():
                continue
            pw = secrets.token_urlsafe(9)
            User.objects.create_user(role, password=pw).groups.add(g)
            lines.append("%-10s %s" % (role, pw))
        if lines:
            with open(users_file, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        tokens = json.loads(tokens_file.read_text(encoding="utf-8")) if tokens_file.exists() else {}
        for vid, label in ((1, "Vest 1"), (2, "Vest 2"), (3, "Vest 3")):
            if Kit.objects.filter(vest_id=vid).exists():
                continue
            tok = secrets.token_urlsafe(24)
            k = Kit.objects.create(vest_id=vid, label=label, site="Site A", token_hash=engine.hash_token(tok), token_hint=tok[-4:])
            engine.ensure_nodes(k)
            tokens[str(vid)] = tok
        tokens_file.write_text(json.dumps(tokens, indent=1), encoding="utf-8")
        for eid, name in WORKERS:
            Worker.objects.get_or_create(employee_id=eid, defaults={"name": name, "site": "Site A"})
        rs = RuleSettings.get()
        rs.violation_threshold_s, rs.reward_min_minutes = 30, 2
        rs.save()
        admin = User.objects.get(username="admin")
        for vid, eid in ((1, "E101"), (2, "E102")):
            k, w = Kit.objects.get(vest_id=vid), Worker.objects.get(employee_id=eid)
            if not k.assignments.filter(end__isnull=True).exists() and not w.assignments.filter(end__isnull=True).exists():
                engine.assign(k, w, admin)
        self.stdout.write("demo data ready. Users and passwords: %s (new this run: %d). Kit tokens: %s" %
                          (users_file, len(lines), tokens_file))
