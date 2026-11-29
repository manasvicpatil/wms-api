import os
from datetime import timedelta
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AuthToken, Role, User
from warehouse.models import Movement, Pallet, Shuttle
from warehouse.services import daily_history

PW = "Correct-Horse-Battery-9"


def make_user(username, role):
    user = User(username=username, role=role)
    user.set_password(PW)
    user.save()
    return user


class Base(TestCase):
    def setUp(self):
        self.admin = make_user("admin1", Role.ADMIN)
        self.auditor = make_user("auditor1", Role.AUDITOR)
        self.tech = make_user("tech1", Role.TECHNICIAN)

    def client_for(self, user):
        client = APIClient()
        res = client.post("/api/auth/login/", {"username": user.username, "password": PW}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {res.data['token']}")
        return client

    def load(self, client, **overrides):
        body = {"pallet_number": "P-100", "barcode": "1234567890", "product_name": "Widgets", "quantity": 5, "location": "B2"}
        body.update(overrides)
        return client.post("/api/operations/load/", body, format="json")


class AuthTests(Base):
    def test_health_is_public(self):
        res = self.client.get("/health/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "ok")

    def test_requires_authentication(self):
        self.assertEqual(APIClient().get("/api/warehouse/").status_code, 401)

    def test_bad_password_and_inactive_user_rejected_with_same_message(self):
        c = APIClient()
        bad = c.post("/api/auth/login/", {"username": "tech1", "password": "nope-nope-nope"}, format="json")
        self.tech.is_active = False
        self.tech.save()
        inactive = c.post("/api/auth/login/", {"username": "tech1", "password": PW}, format="json")
        self.assertEqual(bad.status_code, 401)
        self.assertEqual(inactive.status_code, 401)
        self.assertEqual(bad.data["detail"], inactive.data["detail"])

    def test_logout_revokes_token(self):
        c = self.client_for(self.auditor)
        self.assertEqual(c.post("/api/auth/logout/").status_code, 204)
        self.assertEqual(c.get("/api/auth/me/").status_code, 401)

    def test_expired_token_rejected(self):
        c = self.client_for(self.auditor)
        AuthToken.objects.update(last_used=timezone.now() - timedelta(hours=13))
        self.assertEqual(c.get("/api/auth/me/").status_code, 401)


class PermissionTests(Base):
    def test_all_roles_can_view_map_and_shuttle(self):
        for user in (self.admin, self.auditor, self.tech):
            c = self.client_for(user)
            self.assertEqual(c.get("/api/warehouse/").status_code, 200)
            shuttle = c.get("/api/shuttle/")
            self.assertEqual(shuttle.status_code, 200)
            self.assertEqual(shuttle.data["identifier"], "SHUTTLE-01")

    def test_auditor_cannot_load_or_unload(self):
        c = self.client_for(self.auditor)
        self.assertEqual(self.load(c).status_code, 403)
        self.assertEqual(c.post("/api/operations/unload/", {"location": "B2"}, format="json").status_code, 403)
        self.assertFalse(Pallet.objects.exists())

    def test_dashboard_auditor_and_admin_only(self):
        self.assertEqual(self.client_for(self.auditor).get("/api/dashboard/").status_code, 200)
        self.assertEqual(self.client_for(self.admin).get("/api/dashboard/").status_code, 200)
        self.assertEqual(self.client_for(self.tech).get("/api/dashboard/").status_code, 403)

    def test_user_admin_admin_only(self):
        self.assertEqual(self.client_for(self.tech).get("/api/users/").status_code, 403)
        self.assertEqual(self.client_for(self.auditor).get("/api/users/").status_code, 403)
        self.assertEqual(self.client_for(self.admin).get("/api/users/").status_code, 200)

    def test_admin_can_operate_stock(self):
        self.assertEqual(self.load(self.client_for(self.admin)).status_code, 201)


class LoadUnloadTests(Base):
    def test_load_then_unload(self):
        c = self.client_for(self.tech)
        res = self.load(c, pallet_number="p-1", location="c3")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["pallet"]["location"], "C3")
        self.assertEqual(res.data["pallet"]["pallet_number"], "P-1")
        self.assertEqual(res.data["warehouse"]["summary"]["occupied"], 1)
        self.assertEqual(Movement.objects.filter(kind="load").count(), 1)

        pallet_id = res.data["pallet"]["id"]
        res = c.post("/api/operations/unload/", {"location": "C3", "pallet_id": pallet_id}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        pallet = Pallet.objects.get(pk=pallet_id)
        self.assertEqual(pallet.status, "unloaded")
        self.assertIsNone(pallet.location)
        self.assertEqual(pallet.last_location_code, "C3")
        self.assertEqual(res.data["warehouse"]["summary"]["occupied"], 0)
        shuttle = Shuttle.objects.get()
        self.assertIn("C3 → A1", shuttle.last_task)

    def test_cannot_load_to_transfer_point(self):
        res = self.load(self.client_for(self.tech), location="A1")
        self.assertEqual(res.status_code, 400)
        self.assertIn("location", res.data["errors"])

    def test_cannot_load_occupied_location(self):
        c = self.client_for(self.tech)
        self.load(c)
        res = self.load(c, pallet_number="P-2", barcode="99999999")
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data["code"], "location_occupied")

    def test_duplicate_pallet_and_barcode_rejected_while_in_stock(self):
        c = self.client_for(self.tech)
        self.load(c)
        self.assertEqual(self.load(c, location="B3", barcode="55555555").data["code"], "duplicate_pallet")
        self.assertEqual(self.load(c, location="B3", pallet_number="P-9").data["code"], "duplicate_barcode")

    def test_pallet_number_reusable_after_unload(self):
        c = self.client_for(self.tech)
        self.load(c)
        c.post("/api/operations/unload/", {"location": "B2"}, format="json")
        self.assertEqual(self.load(c, location="D4").status_code, 201)

    def test_validation_errors(self):
        c = self.client_for(self.tech)
        for field, value in [
            ("quantity", 0),
            ("quantity", 100001),
            ("quantity", "abc"),
            ("barcode", "12 34"),
            ("pallet_number", "bad pallet!"),
            ("product_name", " "),
            ("location", "F9"),
        ]:
            res = self.load(c, **{field: value})
            self.assertEqual(res.status_code, 400, (field, value))
            self.assertIn(field, res.data["errors"])
        self.assertFalse(Pallet.objects.exists())

    def test_unload_empty_location(self):
        res = self.client_for(self.tech).post("/api/operations/unload/", {"location": "E5"}, format="json")
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data["code"], "location_empty")

    def test_unload_stale_pallet_id_rejected(self):
        c = self.client_for(self.tech)
        first = self.load(c).data["pallet"]["id"]
        c.post("/api/operations/unload/", {"location": "B2"}, format="json")
        self.load(c, pallet_number="P-2", barcode="22222222")
        res = c.post("/api/operations/unload/", {"location": "B2", "pallet_id": first}, format="json")
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data["code"], "stale_state")
        self.assertTrue(Pallet.objects.filter(pallet_number="P-2", status="in_stock").exists())

    def test_operations_blocked_when_shuttle_offline(self):
        Shuttle.objects.update(status="offline")
        res = self.load(self.client_for(self.tech))
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data["code"], "shuttle_unavailable")


class UserAdminTests(Base):
    def test_create_user_and_login(self):
        c = self.client_for(self.admin)
        res = c.post("/api/users/", {"username": "newtech", "password": "Another-Strong-77", "role": "technician"}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        login = APIClient().post("/api/auth/login/", {"username": "newtech", "password": "Another-Strong-77"}, format="json")
        self.assertEqual(login.status_code, 200)

    def test_cannot_create_admin_or_weak_password(self):
        c = self.client_for(self.admin)
        self.assertEqual(c.post("/api/users/", {"username": "x1x", "password": "Another-Strong-77", "role": "admin"}, format="json").status_code, 400)
        self.assertEqual(c.post("/api/users/", {"username": "x2x", "password": "short", "role": "auditor"}, format="json").status_code, 400)
        self.assertEqual(c.post("/api/users/", {"username": "x3x", "password": "has space in it 123", "role": "auditor"}, format="json").status_code, 400)

    def test_remove_access_revokes_sessions(self):
        tech_client = self.client_for(self.tech)
        res = self.client_for(self.admin).delete(f"/api/users/{self.tech.pk}/")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.data["is_active"])
        self.assertEqual(tech_client.get("/api/warehouse/").status_code, 401)

    def test_role_change_and_password_reset(self):
        c = self.client_for(self.admin)
        self.assertEqual(c.patch(f"/api/users/{self.tech.pk}/", {"role": "auditor"}, format="json").data["role"], "auditor")
        self.assertEqual(c.post(f"/api/users/{self.tech.pk}/set-password/", {"password": "Brand-New-Pass-42"}, format="json").status_code, 200)
        login = APIClient().post("/api/auth/login/", {"username": "tech1", "password": "Brand-New-Pass-42"}, format="json")
        self.assertEqual(login.status_code, 200)

    def test_admin_cannot_modify_self_or_other_admins(self):
        other = make_user("admin2", Role.ADMIN)
        c = self.client_for(self.admin)
        self.assertEqual(c.delete(f"/api/users/{self.admin.pk}/").status_code, 403)
        self.assertEqual(c.delete(f"/api/users/{other.pk}/").status_code, 403)


class HistoryAndSeedTests(TestCase):
    ENV = {
        "EVAL_ADMIN_USERNAME": "demo_admin",
        "EVAL_ADMIN_PASSWORD": "admin-pass-1234567",
        "EVAL_AUDITOR_USERNAME": "demo_auditor",
        "EVAL_AUDITOR_PASSWORD": "auditor-pass-1234567",
        "EVAL_TECHNICIAN_USERNAME": "demo_technician",
        "EVAL_TECHNICIAN_PASSWORD": "tech-pass-1234567",
    }

    def test_seed_is_idempotent_and_history_matches_current_state(self):
        with mock.patch.dict(os.environ, self.ENV):
            call_command("seed_demo", verbosity=0)
            pallets, movements = Pallet.objects.count(), Movement.objects.count()
            call_command("seed_demo", verbosity=0)
        self.assertEqual(User.objects.filter(username__startswith="demo_").count(), 3)
        self.assertEqual(Pallet.objects.count(), pallets)
        self.assertEqual(Movement.objects.count(), movements)
        self.assertTrue(User.objects.get(username="demo_technician").check_password("tech-pass-1234567"))

        history = daily_history(7)
        self.assertEqual(len(history), 7)
        in_stock = Pallet.objects.filter(status="in_stock").count()
        self.assertEqual(history[-1]["occupied"], in_stock)
        self.assertTrue(history[-1]["is_live"])
        for day in history:
            self.assertEqual(day["occupied"] + day["on_hold"] + day["free"], 24)

    def test_seed_does_not_touch_existing_stock(self):
        tech = make_user("t", Role.TECHNICIAN)
        client = APIClient()
        token = client.post("/api/auth/login/", {"username": "t", "password": PW}, format="json").data["token"]
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        client.post("/api/operations/load/", {"pallet_number": "KEEP-1", "barcode": "11112222", "product_name": "Keep", "quantity": 1, "location": "E5"}, format="json")
        with mock.patch.dict(os.environ, self.ENV):
            call_command("seed_demo", verbosity=0)
        self.assertEqual(Pallet.objects.count(), 1)
        self.assertEqual(Pallet.objects.get().pallet_number, "KEEP-1")
        self.assertIsNotNone(tech.pk)


class HoldTests(Base):
    def test_hold_blocks_load_and_release_restores(self):
        c = self.client_for(self.tech)
        res = c.post("/api/locations/D3/hold/", {"reason": "  Broken   rail  "}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["hold"]["reason"], "Broken rail")
        loc = next(l for l in res.data["warehouse"]["locations"] if l["code"] == "D3")
        self.assertEqual(loc["state"], "on_hold")
        self.assertEqual(res.data["warehouse"]["summary"]["on_hold"], 1)
        self.assertEqual(res.data["warehouse"]["summary"]["free"], 23)

        blocked = self.load(c, location="D3")
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.data["code"], "location_on_hold")
        self.assertEqual(c.post("/api/locations/D3/hold/", {"reason": "again"}, format="json").data["code"], "already_on_hold")

        released = c.delete("/api/locations/D3/hold/")
        self.assertEqual(released.status_code, 200)
        self.assertEqual(self.load(c, location="D3").status_code, 201)
        self.assertEqual(c.delete("/api/locations/D3/hold/").data["code"], "not_on_hold")

    def test_hold_rules(self):
        c = self.client_for(self.tech)
        self.load(c)  # B2 occupied
        self.assertEqual(c.post("/api/locations/B2/hold/", {"reason": "x y z"}, format="json").data["code"], "location_occupied")
        self.assertEqual(c.post("/api/locations/A1/hold/", {"reason": "x y z"}, format="json").status_code, 400)
        self.assertEqual(c.post("/api/locations/C3/hold/", {"reason": "x"}, format="json").status_code, 400)
        self.assertEqual(self.client_for(self.auditor).post("/api/locations/C3/hold/", {"reason": "inspection"}, format="json").status_code, 403)

    def test_history_counts_holds(self):
        c = self.client_for(self.tech)
        c.post("/api/locations/E4/hold/", {"reason": "Cleaning"}, format="json")
        today = daily_history(7)[-1]
        self.assertEqual(today["on_hold"], 1)
        self.assertEqual(today["occupied"] + today["on_hold"] + today["free"], 24)
        dash = self.client_for(self.auditor).get("/api/dashboard/").data
        self.assertEqual(dash["current"]["on_hold"], 1)
        self.assertEqual(dash["active_holds"][0]["location"], "E4")


class FilterTests(Base):
    def test_movement_and_pallet_filters(self):
        c = self.client_for(self.tech)
        self.load(c, pallet_number="ALPHA-1", product_name="Apples")
        self.load(c, pallet_number="BETA-2", barcode="22223333", product_name="Bananas", location="C3")
        c.post("/api/operations/unload/", {"location": "B2"}, format="json")
        today = timezone.localdate().isoformat()

        unloads = c.get("/api/movements/?kind=unload").data
        self.assertEqual([m["pallet_number"] for m in unloads], ["ALPHA-1"])
        self.assertEqual(len(c.get("/api/movements/?search=banana").data), 1)
        self.assertEqual(len(c.get(f"/api/movements/?user=tech&date_from={today}&date_to={today}").data), 3)
        self.assertEqual(len(c.get("/api/movements/?date_from=2000-01-01&date_to=2000-01-02").data), 0)
        self.assertEqual(c.get("/api/movements/?date_from=bad").status_code, 400)
        self.assertEqual(c.get(f"/api/movements/?date_from={today}&date_to=2000-01-01").status_code, 400)

        self.assertEqual(len(c.get("/api/pallets/?status=unloaded").data), 1)
        self.assertEqual(len(c.get("/api/pallets/?status=all").data), 2)
        self.assertEqual(len(c.get(f"/api/pallets/?loaded_from={today}").data), 1)
        self.assertEqual(len(c.get("/api/pallets/?location=C3").data), 1)


class ProfileTests(Base):
    PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="

    def test_update_profile_and_avatar(self):
        c = self.client_for(self.auditor)
        res = c.patch("/api/auth/me/", {"first_name": " Asha ", "last_name": "Rao", "avatar": self.PNG}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["display_name"], "Asha Rao")
        self.assertEqual(res.data["role"], "auditor")
        self.assertEqual(c.patch("/api/auth/me/", {"avatar": "data:text/html;base64,AAAA"}, format="json").status_code, 400)
        # Role cannot be changed through the profile.
        c.patch("/api/auth/me/", {"role": "admin"}, format="json")
        self.auditor.refresh_from_db()
        self.assertEqual(self.auditor.role, "auditor")

    def test_change_password_keeps_this_session_only(self):
        c = self.client_for(self.tech)
        other = self.client_for(self.tech)
        bad = c.post("/api/auth/change-password/", {"current_password": "wrong-one-123", "new_password": "Brand-New-Pass-42"}, format="json")
        self.assertEqual(bad.status_code, 400)
        ok = c.post("/api/auth/change-password/", {"current_password": PW, "new_password": "Brand-New-Pass-42"}, format="json")
        self.assertEqual(ok.status_code, 200, ok.data)
        self.assertEqual(c.get("/api/auth/me/").status_code, 200)
        self.assertEqual(other.get("/api/auth/me/").status_code, 401)

    def test_logout_all(self):
        a, b = self.client_for(self.tech), self.client_for(self.tech)
        self.assertEqual(a.post("/api/auth/logout-all/").status_code, 204)
        self.assertEqual(b.get("/api/auth/me/").status_code, 401)


class OccupancyHistoryTests(Base):
    def test_paging_and_permissions(self):
        c = self.client_for(self.auditor)
        res = c.get("/api/occupancy-history/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data["history"]), 7)
        self.assertTrue(res.data["history"][-1]["is_live"])
        prev = c.get("/api/occupancy-history/?end=2026-01-07").data
        self.assertEqual(prev["history"][0]["date"], "2026-01-01")
        self.assertFalse(any(d["is_live"] for d in prev["history"]))
        future = c.get("/api/occupancy-history/?end=2999-01-01").data
        self.assertEqual(future["end"], future["today"])
        self.assertEqual(c.get("/api/occupancy-history/?end=bad").status_code, 400)
        self.assertEqual(self.client_for(self.tech).get("/api/occupancy-history/").status_code, 403)
