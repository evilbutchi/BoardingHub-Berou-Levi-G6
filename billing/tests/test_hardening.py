"""PD3 hardening tests for the core feature (Monthly Billing and Payment Recording).

Grouped by what the PD3 checklist asks for:
  * valid input              -> ValidInputTests
  * invalid input            -> InvalidInputTests
  * login required           -> LoginRequiredTests
  * another user's record    -> BlockedAccessTests
plus error pages, delete confirmation, data integrity, query counts and the
.env settings validation (PD2 issue ISS-02).
"""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, connection, transaction
from django.test import Client, SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from billing.models import Bill, Contract, Payment, Room, UtilityReading
from billing.services import lock_bill, lock_room
from config.env import env_bool, env_decimal, env_int, env_list

from .test_billing import BillingFlowTestCase, BillingTestCase, reading_payload


def contract_payload(room, tenant, **overrides):
    data = {
        "tenant": tenant.pk,
        "room": room.pk,
        "monthly_rate": "3500.00",
        "deposit": "3500.00",
        "start_date": "2026-02-01",
        "end_date": "",
    }
    data.update(overrides)
    return data


def payment_payload(**overrides):
    data = {"amount": "500.00", "paid_on": "2026-11-20", "method": "cash", "reference": ""}
    data.update(overrides)
    return data


class HardeningTestCase(BillingFlowTestCase):
    """Billing flow fixtures: self.contract (tenant, room 101, from 2026-01-01); today is 2026-11-23."""

    def as_user(self, user):
        self.client.logout()
        self.login(user)


# --------------------------------------------------------------- valid input
class ValidInputTests(HardeningTestCase):
    def test_valid_reading_saves_reading_and_bill_then_redirects(self):
        resp = self.record(month="2026-11")
        # Redirect after POST, so refreshing the page can't submit the form again.
        self.assertRedirects(resp, reverse("billing:reading_list"), fetch_redirect_response=False)
        reading = UtilityReading.objects.get()
        self.assertEqual(Bill.objects.get().reading, reading)
        follow = self.client.get(resp.url)
        self.assertContains(follow, "Reading saved. Bill for November 2026 generated")

    def test_valid_payment_is_saved_with_success_message(self):
        bill = self.make_bill(month="2026-11")
        self.as_user(self.landlord)
        resp = self.client.post(
            reverse("billing:payment_create", args=[bill.pk]), payment_payload(), follow=True
        )
        self.assertRedirects(resp, reverse("billing:bill_detail", args=[bill.pk]))
        self.assertContains(resp, "Payment of ₱500.00 recorded.")
        self.assertEqual(Payment.objects.get().amount, Decimal("500.00"))

    def test_contract_dates_can_change_while_covering_billed_months(self):
        self.record(month="2026-03")
        self.as_user(self.landlord)
        resp = self.client.post(
            reverse("billing:contract_edit", args=[self.contract.pk]),
            contract_payload(
                self.contract.room, self.tenant, start_date="2026-03-15", end_date="2027-03-31"
            ),
        )
        self.assertRedirects(resp, reverse("billing:contract_detail", args=[self.contract.pk]))
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.start_date, date(2026, 3, 15))


# ------------------------------------------------------------- invalid input
class InvalidInputTests(HardeningTestCase):
    def test_invalid_reading_saves_nothing_and_explains_why(self):
        resp = self.record(month="2026-11", e_prev="100", e_cur="50")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Please fix the errors below")
        self.assertContains(resp, "can&#x27;t be lower than the previous")
        self.assertFalse(UtilityReading.objects.exists())
        self.assertFalse(Bill.objects.exists())

    def test_server_side_validation_without_browser_checks(self):
        # Posting directly (no HTML "required"/"min" in play) still gets validated.
        self.as_user(self.caretaker)
        resp = self.client.post(reverse("billing:reading_create", args=[self.contract.pk]), {})
        form = resp.context["form"]
        for field in ("billing_month", "electricity_previous", "electricity_current", "water_previous", "water_current"):
            self.assertIn(field, form.errors, field)
        self.assertFalse(UtilityReading.objects.exists())

    def test_payment_cannot_be_dated_before_the_contract_started(self):
        bill = self.make_bill(month="2026-11")
        self.as_user(self.landlord)
        resp = self.client.post(
            reverse("billing:payment_create", args=[bill.pk]), payment_payload(paid_on="2025-12-31")
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("before the contract started", resp.context["form"].errors["paid_on"][0])
        self.assertFalse(Payment.objects.exists())

    def test_new_contract_cannot_end_in_the_past(self):
        room = self.make_room("102")
        self.as_user(self.landlord)
        resp = self.client.post(
            reverse("billing:contract_create"),
            contract_payload(room, self.other_tenant, end_date="2026-11-01"),
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("can't end in the past", resp.context["form"].errors["end_date"][0])
        self.assertEqual(Contract.objects.count(), 1)

    def test_contract_edit_cannot_leave_billed_months_uncovered(self):
        self.record(month="2026-03")
        self.as_user(self.landlord)
        url = reverse("billing:contract_edit", args=[self.contract.pk])

        resp = self.client.post(url, contract_payload(self.contract.room, self.tenant, start_date="2026-04-01"))
        self.assertIn("can't start after that month", resp.context["form"].errors["start_date"][0])

        resp = self.client.post(
            url, contract_payload(self.contract.room, self.tenant, start_date="2026-01-01", end_date="2026-02-15")
        )
        self.assertIn("can't end before that month", resp.context["form"].errors["end_date"][0])

        self.contract.refresh_from_db()
        self.assertEqual(self.contract.start_date, date(2026, 1, 1))
        self.assertIsNone(self.contract.end_date)

    def test_ended_contract_needs_an_end_date(self):
        self.as_user(self.landlord)
        self.client.post(reverse("billing:contract_end", args=[self.contract.pk]))
        resp = self.client.post(
            reverse("billing:contract_edit", args=[self.contract.pk]),
            contract_payload(self.contract.room, self.tenant, start_date="2026-01-01", end_date=""),
        )
        self.assertIn("needs an end date", resp.context["form"].errors["end_date"][0])
        self.contract.refresh_from_db()
        self.assertIsNotNone(self.contract.end_date)


# ---------------------------------------------------------- invalid ids / errors
class ErrorPageTests(HardeningTestCase):
    def test_unknown_ids_show_the_custom_404_page(self):
        self.as_user(self.landlord)
        for name in (
            "billing:room_edit",
            "billing:contract_detail",
            "billing:contract_edit",
            "billing:reading_edit",
            "billing:bill_detail",
            "billing:payment_create",
            "billing:payment_edit",
            "billing:payment_delete",
        ):
            resp = self.client.get(reverse(name, args=[999999]))
            self.assertEqual(resp.status_code, 404, name)
            self.assertTemplateUsed(resp, "404.html")
        self.assertContains(resp, "Page not found", status_code=404)

    def test_non_numeric_id_is_a_404_not_a_crash(self):
        self.as_user(self.landlord)
        resp = self.client.get("/billing/bills/abc/")
        self.assertEqual(resp.status_code, 404)
        self.assertContains(resp, "Page not found", status_code=404)

    def test_unexpected_error_shows_the_custom_500_page_without_a_traceback(self):
        self.as_user(self.landlord)
        self.client.raise_request_exception = False
        with patch("billing.views_billing.bills_with_payments", side_effect=RuntimeError("boom")):
            with self.assertLogs("django.request", level="ERROR"):
                resp = self.client.get(reverse("billing:bill_list"))
        self.assertEqual(resp.status_code, 500)
        self.assertContains(resp, "Something went wrong", status_code=500)
        self.assertNotContains(resp, "Traceback", status_code=500)
        self.assertNotContains(resp, "boom", status_code=500)

    def test_missing_csrf_token_shows_the_custom_403_page(self):
        client = Client(enforce_csrf_checks=True)
        client.login(username=self.landlord.username, password="Str0ng-Pass-9271")
        resp = client.post(reverse("billing:room_create"), {"room_number": "999"})
        self.assertEqual(resp.status_code, 403)
        self.assertContains(resp, "This form has expired", status_code=403)
        self.assertFalse(Room.objects.filter(room_number="999").exists())


# ------------------------------------------------------------ login required
class LoginRequiredTests(HardeningTestCase):
    def test_every_core_feature_url_requires_login_for_get_and_post(self):
        bill = self.make_bill(month="2026-11")
        payment = Payment.objects.create(
            bill=bill, amount=Decimal("100"), paid_on=self.TODAY, recorded_by=self.landlord
        )
        room, contract, reading = self.contract.room, self.contract, bill.reading
        urls = [
            reverse("billing:room_list"),
            reverse("billing:room_create"),
            reverse("billing:room_edit", args=[room.pk]),
            reverse("billing:room_delete", args=[room.pk]),
            reverse("billing:contract_list"),
            reverse("billing:contract_create"),
            reverse("billing:contract_detail", args=[contract.pk]),
            reverse("billing:contract_edit", args=[contract.pk]),
            reverse("billing:contract_end", args=[contract.pk]),
            reverse("billing:contract_delete", args=[contract.pk]),
            reverse("billing:reading_list"),
            reverse("billing:reading_create", args=[contract.pk]),
            reverse("billing:reading_edit", args=[reading.pk]),
            reverse("billing:reading_delete", args=[reading.pk]),
            reverse("billing:bill_list"),
            reverse("billing:bill_detail", args=[bill.pk]),
            reverse("billing:payment_create", args=[bill.pk]),
            reverse("billing:payment_edit", args=[payment.pk]),
            reverse("billing:payment_delete", args=[payment.pk]),
            reverse("billing:my_contract"),
            reverse("billing:my_bills"),
        ]
        self.client.logout()
        login_url = reverse("accounts:login")
        for url in urls:
            for method in (self.client.get, self.client.post):
                resp = method(url)
                self.assertEqual(resp.status_code, 302, url)
                self.assertTrue(resp.url.startswith(login_url), url)
        # Nothing was created, changed or deleted by the anonymous requests.
        self.assertEqual(Room.objects.count(), 1)
        self.assertTrue(Contract.objects.get(pk=contract.pk).is_active)
        self.assertEqual(UtilityReading.objects.count(), 1)
        self.assertEqual(Payment.objects.count(), 1)


# ------------------------------------------------------ another user's record
class BlockedAccessTests(HardeningTestCase):
    def setUp(self):
        super().setUp()
        self.other_contract = self.make_contract(tenant=self.other_tenant, room=self.make_room("102"))
        self.other_bill = self.make_bill(
            month="2026-11", e_prev="0", e_cur="10", w_prev="0", w_cur="1", contract=self.other_contract
        )

    def test_tenant_changing_the_bill_id_in_the_url_gets_404(self):
        self.as_user(self.tenant)
        resp = self.client.get(reverse("billing:bill_detail", args=[self.other_bill.pk]))
        self.assertEqual(resp.status_code, 404)
        self.assertTemplateUsed(resp, "404.html")
        self.assertNotContains(resp, self.other_tenant.display_name, status_code=404)

    def test_caretaker_cannot_edit_or_delete_another_caretakers_reading_by_id(self):
        self.record(month="2026-11", by=self.caretaker)
        reading = UtilityReading.objects.get(contract=self.contract)
        self.as_user(self.caretaker2)
        for url in (
            reverse("billing:reading_edit", args=[reading.pk]),
            reverse("billing:reading_delete", args=[reading.pk]),
        ):
            resp = self.client.get(url)
            self.assertRedirects(resp, reverse("billing:reading_list"), fetch_redirect_response=False)
        self.client.post(reverse("billing:reading_edit", args=[reading.pk]), reading_payload(month="2026-11", e_cur="999"))
        self.client.post(reverse("billing:reading_delete", args=[reading.pk]))
        reading.refresh_from_db()
        self.assertEqual(reading.electricity_current, Decimal("150.00"))

    def test_roles_are_checked_in_the_view_not_only_by_hidden_buttons(self):
        payment = Payment.objects.create(
            bill=self.other_bill, amount=Decimal("100"), paid_on=self.TODAY, recorded_by=self.landlord
        )
        for user in (self.tenant, self.caretaker):
            self.as_user(user)
            self.client.post(reverse("billing:payment_create", args=[self.other_bill.pk]), payment_payload())
            self.client.post(reverse("billing:payment_edit", args=[payment.pk]), payment_payload(amount="1"))
            self.client.post(reverse("billing:payment_delete", args=[payment.pk]))
            self.client.post(reverse("billing:room_delete", args=[self.make_room(f"9{user.pk}").pk]))
            self.client.post(
                reverse("billing:contract_edit", args=[self.other_contract.pk]),
                contract_payload(self.other_contract.room, self.other_tenant, monthly_rate="1.00"),
            )
        payment.refresh_from_db()
        self.assertEqual(payment.amount, Decimal("100.00"))
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(Room.objects.filter(room_number__startswith="9").count(), 2)
        self.other_contract.refresh_from_db()
        self.assertEqual(self.other_contract.monthly_rate, Decimal("3000.00"))


# -------------------------------------------------------- delete confirmation
class DeleteConfirmationTests(HardeningTestCase):
    def test_get_on_delete_and_end_urls_only_shows_a_confirmation(self):
        spare_room = self.make_room("102")
        spare_contract = self.make_contract(tenant=self.other_tenant, room=self.make_room("103"))
        bill = self.make_bill(month="2026-11")
        payment = Payment.objects.create(
            bill=bill, amount=Decimal("100"), paid_on=self.TODAY, recorded_by=self.landlord
        )
        other_bill = self.make_bill(month="2026-11", e_prev="0", e_cur="5", w_prev="0", w_cur="1", contract=spare_contract)
        self.as_user(self.landlord)
        for url in (
            reverse("billing:room_delete", args=[spare_room.pk]),
            reverse("billing:contract_end", args=[self.contract.pk]),
            reverse("billing:reading_delete", args=[other_bill.reading.pk]),
            reverse("billing:payment_delete", args=[payment.pk]),
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)
            self.assertTemplateUsed(resp, "billing/confirm.html")
            self.assertContains(resp, 'method="post"')
            self.assertContains(resp, "csrfmiddlewaretoken")
        self.assertTrue(Room.objects.filter(pk=spare_room.pk).exists())
        self.assertTrue(Contract.objects.get(pk=self.contract.pk).is_active)
        self.assertEqual(UtilityReading.objects.count(), 2)
        self.assertEqual(Payment.objects.count(), 1)

    def test_confirming_with_post_deletes(self):
        room = self.make_room("102")
        self.as_user(self.landlord)
        resp = self.client.post(reverse("billing:room_delete", args=[room.pk]), follow=True)
        self.assertContains(resp, "Room 102 was deleted.")
        self.assertFalse(Room.objects.filter(pk=room.pk).exists())

    def test_other_http_methods_are_refused(self):
        room = self.make_room("102")
        self.as_user(self.landlord)
        self.assertEqual(self.client.put(reverse("billing:room_delete", args=[room.pk])).status_code, 405)
        self.assertEqual(self.client.delete(reverse("billing:room_delete", args=[room.pk])).status_code, 405)
        self.assertTrue(Room.objects.filter(pk=room.pk).exists())

    def test_blocked_delete_explains_instead_of_asking(self):
        self.record(month="2026-11")
        self.as_user(self.landlord)
        resp = self.client.get(reverse("billing:contract_delete", args=[self.contract.pk]), follow=True)
        self.assertTemplateNotUsed(resp, "billing/confirm.html")
        self.assertContains(resp, "End it instead")
        resp = self.client.get(reverse("billing:room_delete", args=[self.contract.room.pk]), follow=True)
        self.assertContains(resp, "contract history")


# ------------------------------------------------------------- data integrity
class DataIntegrityTests(HardeningTestCase):
    def test_payment_is_validated_while_the_bill_is_locked(self):
        bill = self.make_bill(month="2026-11")
        self.as_user(self.landlord)
        with patch("billing.views_billing.lock_bill", wraps=lock_bill) as locked:
            self.client.post(reverse("billing:payment_create", args=[bill.pk]), payment_payload())
        locked.assert_called_once_with(bill.pk)
        self.assertEqual(Payment.objects.count(), 1)

    def test_reading_is_validated_while_the_room_is_locked(self):
        self.as_user(self.caretaker)
        with patch("billing.views_billing.lock_room", wraps=lock_room) as locked:
            self.client.post(
                reverse("billing:reading_create", args=[self.contract.pk]), reading_payload(month="2026-11")
            )
        locked.assert_called_once_with(self.contract.room_id)
        self.assertEqual(UtilityReading.objects.count(), 1)

    def test_lost_race_on_contract_constraint_becomes_a_form_error(self):
        room = self.make_room("102")
        self.as_user(self.landlord)
        with patch.object(Contract, "save", side_effect=IntegrityError("one_active_contract_per_room")):
            resp = self.client.post(reverse("billing:contract_create"), contract_payload(room, self.other_tenant))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "was just given another active contract")
        self.assertEqual(Contract.objects.count(), 1)

    def test_database_constraints_reject_impossible_bills_and_rooms(self):
        bill = self.make_bill(month="2026-11")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Bill.objects.filter(pk=bill.pk).update(total_amount=Decimal("-1.00"))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Bill.objects.filter(pk=bill.pk).update(due_date=date(2026, 10, 1))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Room.objects.create(room_number="", created_by=self.landlord)

    def test_deleting_a_reading_removes_its_bill_in_the_same_transaction(self):
        self.record(month="2026-11")
        reading = UtilityReading.objects.get()
        self.as_user(self.caretaker)
        self.client.post(reverse("billing:reading_delete", args=[reading.pk]))
        self.assertFalse(UtilityReading.objects.exists())
        self.assertFalse(Bill.objects.exists())

    def test_list_pages_do_not_run_a_query_per_row(self):
        self.as_user(self.landlord)

        def count(url):
            with CaptureQueriesContext(connection) as ctx:
                self.assertEqual(self.client.get(url).status_code, 200)
            return len(ctx.captured_queries)

        self.make_bill(month="2026-10", e_prev="100", e_cur="120", w_prev="10", w_cur="12")
        rooms_before, readings_before = count(reverse("billing:room_list")), count(reverse("billing:reading_list"))
        for n, tenant in enumerate((self.other_tenant,)):
            contract = self.make_contract(tenant=tenant, room=self.make_room(f"2{n}"))
            self.make_bill(month="2026-10", e_prev="0", e_cur="5", w_prev="0", w_cur="1", contract=contract)
        self.make_room("300")
        self.make_bill(month="2026-11", e_prev="120", e_cur="140", w_prev="12", w_cur="14")
        self.assertEqual(count(reverse("billing:room_list")), rooms_before)
        self.assertEqual(count(reverse("billing:reading_list")), readings_before)


# ------------------------------------------------- .env settings (PD2 ISS-02)
class SettingsValidationTests(SimpleTestCase):
    def test_valid_values_are_parsed(self):
        env = {"RATE": "15.5", "DAY": "28", "FLAG": "True", "HOSTS": "a.com, b.com,"}
        self.assertEqual(env_decimal("RATE", "0", minimum="0", environ=env), Decimal("15.50"))
        self.assertEqual(env_int("DAY", "10", minimum=1, maximum=28, environ=env), 28)
        self.assertIs(env_bool("FLAG", environ=env), True)
        self.assertEqual(env_list("HOSTS", environ=env), ["a.com", "b.com"])

    def test_debug_is_off_unless_turned_on(self):
        self.assertIs(env_bool("DEBUG", default=False, environ={}), False)

    def test_invalid_values_stop_start_up_with_a_clear_message(self):
        bad = [
            lambda: env_decimal("RATE", "abc", minimum="0", environ={}),
            lambda: env_decimal("RATE", "-1", minimum="0", environ={}),
            lambda: env_decimal("RATE", "NaN", minimum="0", environ={}),
            lambda: env_int("BILL_DUE_DAY", "0", minimum=1, maximum=28, environ={}),
            lambda: env_int("BILL_DUE_DAY", "31", minimum=1, maximum=28, environ={}),
            lambda: env_int("BILL_DUE_DAY", "ten", minimum=1, maximum=28, environ={}),
            lambda: env_bool("DEBUG", environ={"DEBUG": "maybe"}),
        ]
        for make in bad:
            with self.assertRaises(ImproperlyConfigured):
                make()


class StandardFeaturesStillWorkTests(BillingTestCase):
    """Smoke test of the PD1 standard features after the hardening changes."""

    def test_register_login_dashboard_profile_logout(self):
        resp = self.client.post(
            reverse("accounts:register"),
            {
                "first_name": "New",
                "last_name": "Tenant",
                "username": "newtenant",
                "email": "newtenant@example.com",
                "contact_number": "09170000000",
                "password1": "Sturdy-Pass-5521",
                "password2": "Sturdy-Pass-5521",
            },
        )
        self.assertRedirects(resp, reverse("accounts:login"))
        resp = self.client.post(
            reverse("accounts:login"), {"username": "newtenant", "password": "Sturdy-Pass-5521"}
        )
        self.assertRedirects(resp, reverse("accounts:dashboard_tenant"))
        self.assertEqual(self.client.get(reverse("accounts:profile")).status_code, 200)
        self.client.post(reverse("accounts:logout"))
        resp = self.client.get(reverse("accounts:profile"))
        self.assertEqual(resp.status_code, 302)
