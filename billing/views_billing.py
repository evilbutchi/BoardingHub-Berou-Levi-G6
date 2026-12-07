"""Utility readings, bills and payments.

Caretakers record readings, which generate bills. The landlord records payments.
Tenants can only read their own bills and payment history.
"""

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from accounts.decorators import role_required
from accounts.models import User

from .confirm import render_confirm
from .forms import PaymentForm, ReadingForm
from .models import Bill, Contract, Payment, UtilityReading
from .services import bills_with_payments, lock_bill, lock_room, summarize, sync_bill

LANDLORD = User.Role.LANDLORD
CARETAKER = User.Role.CARETAKER
TENANT = User.Role.TENANT

STATUS_FILTERS = ("all", "unpaid", "partial", "overdue", "paid")


# -------------------------------------------------------------------- readings
def _reading_block_reason(user, reading, is_latest=None, has_payments=None):
    """Why this user can't edit or delete the reading, or None if they can.

    `is_latest` and `has_payments` can be passed in when they were already
    worked out for a whole list, to avoid two queries per row.
    """
    if user.role == CARETAKER and reading.recorded_by_id != user.pk:
        return "Caretakers can only change readings they recorded."
    if is_latest is None:
        is_latest = reading.is_latest_for_room
    if not is_latest:
        return (
            "Only the latest reading of a room can be changed, because later readings "
            "continue from it."
        )
    if has_payments is None:
        has_payments = Payment.objects.filter(bill__reading=reading).exists()
    if has_payments:
        return "A payment was already recorded against this bill, so the reading is locked."
    return None


@role_required(LANDLORD, CARETAKER)
def reading_list(request):
    readings = list(
        UtilityReading.objects.select_related(
            "contract__tenant", "contract__room", "recorded_by", "bill"
        ).annotate(has_payments=Exists(Payment.objects.filter(bill__reading=OuterRef("pk"))))
    )
    # Readings come newest first, so the first one seen for a room is its latest.
    latest_by_room = {}
    for reading in readings:
        latest_by_room.setdefault(reading.contract.room_id, reading)
    for reading in readings:
        reading.block_reason = _reading_block_reason(
            request.user,
            reading,
            is_latest=latest_by_room[reading.contract.room_id].pk == reading.pk,
            has_payments=reading.has_payments,
        )

    active = (
        Contract.objects.filter(is_active=True)
        .select_related("tenant", "room")
        .order_by("room__room_number")
    )
    rows = [{"contract": c, "latest": latest_by_room.get(c.room_id)} for c in active]
    return render(request, "billing/reading_list.html", {"rows": rows, "readings": readings})


@role_required(LANDLORD, CARETAKER)
def reading_create(request, contract_pk):
    contract = get_object_or_404(Contract.objects.select_related("tenant", "room"), pk=contract_pk)
    if not contract.is_active:
        messages.error(request, "That contract has ended, so no new readings can be recorded.")
        return redirect("billing:reading_list")

    if request.method != "POST":
        form = ReadingForm(instance=UtilityReading(contract=contract), contract=contract)
        return render(request, "billing/reading_form.html", {"form": form, "contract": contract, "reading": None})

    try:
        with transaction.atomic():
            # Validate while holding the room lock, so a second reading saved at
            # the same moment is checked against this one and can't fork the meter chain.
            lock_room(contract.room_id)
            form = ReadingForm(request.POST, instance=UtilityReading(contract=contract), contract=contract)
            if form.is_valid():
                reading = form.save(commit=False)
                reading.recorded_by = request.user
                reading.save()
                bill = sync_bill(reading)
                messages.success(
                    request,
                    f"Reading saved. Bill for {bill.billing_month:%B %Y} generated: "
                    f"₱{bill.total_amount:,.2f}.",
                )
                return redirect("billing:reading_list")
    except IntegrityError:
        form.add_error(None, "A reading for this month was just saved by someone else. Check the reading list.")
    messages.error(request, "Please fix the errors below and try again.")
    return render(request, "billing/reading_form.html", {"form": form, "contract": contract, "reading": None})


@role_required(LANDLORD, CARETAKER)
def reading_edit(request, pk):
    reading = get_object_or_404(UtilityReading.objects.select_related("contract__room", "contract__tenant"), pk=pk)
    reason = _reading_block_reason(request.user, reading)
    if reason:
        messages.error(request, reason)
        return redirect("billing:reading_list")

    if request.method != "POST":
        form = ReadingForm(instance=reading, contract=reading.contract)
        return render(
            request,
            "billing/reading_form.html",
            {"form": form, "contract": reading.contract, "reading": reading},
        )

    with transaction.atomic():
        lock_room(reading.contract.room_id)
        # Check again under the lock: a later reading or a payment may have appeared.
        reason = _reading_block_reason(request.user, reading)
        if reason:
            messages.error(request, reason)
            return redirect("billing:reading_list")
        form = ReadingForm(request.POST, instance=reading, contract=reading.contract)
        if form.is_valid():
            form.save()
            bill = sync_bill(reading)
            messages.success(request, f"Reading updated. The bill is now ₱{bill.total_amount:,.2f}.")
            return redirect("billing:reading_list")
    messages.error(request, "Please fix the errors below and try again.")
    return render(
        request,
        "billing/reading_form.html",
        {"form": form, "contract": reading.contract, "reading": reading},
    )


@role_required(LANDLORD, CARETAKER)
@require_http_methods(["GET", "POST"])
def reading_delete(request, pk):
    reading = get_object_or_404(UtilityReading.objects.select_related("contract__room", "contract__tenant"), pk=pk)
    if request.method == "GET":
        reason = _reading_block_reason(request.user, reading)
        if reason:
            messages.error(request, reason)
            return redirect("billing:reading_list")
        return render_confirm(
            request,
            title="Delete this reading?",
            question=(
                f"The {reading.billing_month:%B %Y} reading for {reading.contract.room} "
                f"({reading.contract.tenant.display_name}) and the bill generated from it will be deleted."
            ),
            cancel_url=reverse("billing:reading_list"),
        )
    try:
        with transaction.atomic():
            lock_room(reading.contract.room_id)
            reason = _reading_block_reason(request.user, reading)
            if reason:
                messages.error(request, reason)
                return redirect("billing:reading_list")
            Bill.objects.filter(reading=reading).delete()
            reading.delete()
    except ProtectedError:
        messages.error(request, "A payment was already recorded against this bill, so the reading is locked.")
        return redirect("billing:reading_list")
    messages.success(request, "Reading and its bill were deleted.")
    return redirect("billing:reading_list")


# ----------------------------------------------------------------------- bills
@role_required(LANDLORD)
def bill_list(request):
    status = request.GET.get("status", "all")
    if status not in STATUS_FILTERS:
        status = "all"
    bills = list(bills_with_payments())
    totals = summarize(bills)
    if status != "all":
        bills = [b for b in bills if b.status == status]
    return render(
        request,
        "billing/bill_list.html",
        {"bills": bills, "status": status, "filters": STATUS_FILTERS, **totals},
    )


@role_required(LANDLORD, TENANT)
def bill_detail(request, pk):
    bills = bills_with_payments()
    if request.user.role == TENANT:
        # A tenant asking for someone else's bill gets a 404, same as a bill that doesn't exist.
        bills = bills.filter(contract__tenant=request.user)
    bill = get_object_or_404(bills, pk=pk)
    return render(request, "billing/bill_detail.html", {"bill": bill, "payments": bill.payments.all()})


@role_required(TENANT)
def my_bills(request):
    bills = list(bills_with_payments().filter(contract__tenant=request.user))
    totals = summarize(bills)
    return render(request, "billing/my_bills.html", {"bills": bills, **totals})


# -------------------------------------------------------------------- payments
@role_required(LANDLORD)
def payment_create(request, bill_pk):
    bill = get_object_or_404(bills_with_payments(), pk=bill_pk)
    if bill.balance <= 0:
        messages.info(request, "This bill is already fully paid.")
        return redirect("billing:bill_detail", pk=bill.pk)

    if request.method != "POST":
        form = PaymentForm(bill=bill)
        return render(request, "billing/payment_form.html", {"form": form, "bill": bill, "payment": None})

    with transaction.atomic():
        # Lock the bill and reload its payments, so the balance check below can't
        # be passed by two payments submitted at the same moment.
        lock_bill(bill.pk)
        bill = bills_with_payments().get(pk=bill.pk)
        form = PaymentForm(request.POST, bill=bill)
        if form.is_valid():
            payment = form.save(commit=False)
            payment.bill = bill
            payment.recorded_by = request.user
            payment.save()
            messages.success(request, f"Payment of ₱{payment.amount:,.2f} recorded.")
            return redirect("billing:bill_detail", pk=bill.pk)
    messages.error(request, "Please fix the errors below and try again.")
    return render(request, "billing/payment_form.html", {"form": form, "bill": bill, "payment": None})


@role_required(LANDLORD)
def payment_edit(request, pk):
    payment = get_object_or_404(Payment.objects.select_related("bill"), pk=pk)
    bill = get_object_or_404(bills_with_payments(), pk=payment.bill_id)

    if request.method != "POST":
        form = PaymentForm(instance=payment, bill=bill)
        return render(request, "billing/payment_form.html", {"form": form, "bill": bill, "payment": payment})

    with transaction.atomic():
        lock_bill(bill.pk)
        bill = bills_with_payments().get(pk=bill.pk)
        form = PaymentForm(request.POST, instance=payment, bill=bill)
        if form.is_valid():
            form.save()
            messages.success(request, "Payment updated.")
            return redirect("billing:bill_detail", pk=bill.pk)
    messages.error(request, "Please fix the errors below and try again.")
    return render(request, "billing/payment_form.html", {"form": form, "bill": bill, "payment": payment})


@role_required(LANDLORD)
@require_http_methods(["GET", "POST"])
def payment_delete(request, pk):
    payment = get_object_or_404(Payment.objects.select_related("bill__contract__tenant"), pk=pk)
    bill_pk = payment.bill_id
    if request.method == "GET":
        return render_confirm(
            request,
            title="Delete this payment?",
            question=(
                f"The payment of ₱{payment.amount:,.2f} on {payment.paid_on:%B %d, %Y} from "
                f"{payment.bill.contract.tenant.display_name} will be deleted and the bill's balance goes back up."
            ),
            cancel_url=reverse("billing:bill_detail", args=[bill_pk]),
        )
    with transaction.atomic():
        lock_bill(bill_pk)
        payment.delete()
    messages.success(request, "Payment deleted.")
    return redirect("billing:bill_detail", pk=bill_pk)
