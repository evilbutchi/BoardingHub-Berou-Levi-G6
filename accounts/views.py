from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from .decorators import role_required
from billing.models import Contract, Room, UtilityReading
from billing.services import bills_with_payments, month_start, summarize

from .forms import CaretakerCreationForm, ProfileForm, RegistrationForm
from .models import User


def home(request):
    if request.user.is_authenticated:
        return redirect(request.user.get_dashboard_url())
    return redirect("accounts:login")


# ---------------------------------------------------------------- registration
def register(request):
    if request.user.is_authenticated:
        return redirect(request.user.get_dashboard_url())

    form = RegistrationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if form.is_valid():
            form.save()
            messages.success(request, "Account created successfully. You can now log in.")
            return redirect("accounts:login")
        messages.error(request, "Please fix the errors below and try again.")
    return render(request, "accounts/register.html", {"form": form})


# ---------------------------------------------------------------- login/logout
class LoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    redirect_authenticated_user = True

    def get_success_url(self):
        # Honor a safe ?next= (set by @login_required), else go to the role dashboard.
        next_url = self.get_redirect_url()
        if next_url:
            return next_url
        return self.request.user.get_dashboard_url()

    def get_redirect_url(self):
        next_url = self.request.POST.get("next") or self.request.GET.get("next")
        if next_url and url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            return next_url
        return ""

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, f"Welcome back, {form.get_user().display_name}!")
        return response

    def form_invalid(self, form):
        errors = form.non_field_errors()
        messages.error(
            self.request,
            errors[0] if errors else "Please enter your username and password.",
        )
        return super().form_invalid(form)


class LogoutView(auth_views.LogoutView):
    """POST-only logout (Django 5). Ends the session and shows a message."""

    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        messages.success(request, "You have been logged out.")
        return response


# ------------------------------------------------------------------ dashboards
@login_required
def dashboard(request):
    """Send each user to the dashboard for their role."""
    return redirect(request.user.get_dashboard_url())


@role_required(User.Role.LANDLORD)
def dashboard_landlord(request):
    context = {
        "tenant_count": User.objects.filter(role=User.Role.TENANT).count(),
        "caretaker_count": User.objects.filter(role=User.Role.CARETAKER).count(),
        "recent_users": User.objects.exclude(pk=request.user.pk).order_by("-date_joined")[:5],
        "room_count": Room.objects.count(),
        "occupied_count": Contract.objects.filter(is_active=True).count(),
        **summarize(bills_with_payments()),
        "recent_bills": bills_with_payments()[:5],
        "billing_rates": {
            "electricity": settings.ELECTRICITY_RATE_PER_KWH,
            "water": settings.WATER_RATE_PER_CUBIC_METER,
            "due_day": settings.BILL_DUE_DAY,
        },
    }
    return render(request, "accounts/dashboard_landlord.html", context)


@role_required(User.Role.CARETAKER)
def dashboard_caretaker(request):
    month = month_start(timezone.localdate())
    active = Contract.objects.filter(is_active=True).select_related("tenant", "room")
    done_ids = set(
        UtilityReading.objects.filter(billing_month=month, contract__in=active).values_list(
            "contract_id", flat=True
        )
    )
    context = {
        "month": month,
        "pending": [c for c in active if c.pk not in done_ids],
        "done_count": len(done_ids),
        "my_recent": UtilityReading.objects.filter(recorded_by=request.user).select_related(
            "contract__room"
        )[:5],
    }
    return render(request, "accounts/dashboard_caretaker.html", context)


@role_required(User.Role.TENANT)
def dashboard_tenant(request):
    bills = list(bills_with_payments().filter(contract__tenant=request.user))
    context = {
        "contract": Contract.objects.select_related("room")
        .filter(tenant=request.user, is_active=True)
        .first(),
        "recent_bills": bills[:3],
        **summarize(bills),
    }
    return render(request, "accounts/dashboard_tenant.html", context)


# --------------------------------------------------------------------- profile
@login_required
def profile(request):
    # Always the logged-in user's own profile; there is no user id in the URL.
    return render(request, "accounts/profile.html", {"profile_user": request.user})


@login_required
def profile_edit(request):
    is_post = request.method == "POST"
    form = ProfileForm(
        request.POST if is_post else None,
        request.FILES if is_post else None,
        instance=request.user,
    )
    if request.method == "POST":
        if form.is_valid():
            form.save()
            messages.success(request, "Your profile was updated.")
            return redirect("accounts:profile")
        messages.error(request, "Please fix the errors below and try again.")
    return render(request, "accounts/profile_edit.html", {"form": form})


# ------------------------------------------------------- landlord: manage users
@role_required(User.Role.LANDLORD)
def user_list(request):
    users = User.objects.exclude(pk=request.user.pk)
    return render(request, "accounts/user_list.html", {"users": users})


@role_required(User.Role.LANDLORD)
def caretaker_create(request):
    form = CaretakerCreationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if form.is_valid():
            user = form.save()
            messages.success(request, f"Caretaker account created for {user.display_name}.")
            return redirect("accounts:user_list")
        messages.error(request, "Please fix the errors below and try again.")
    return render(request, "accounts/caretaker_form.html", {"form": form})
