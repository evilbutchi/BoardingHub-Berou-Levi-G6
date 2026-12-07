"""Confirmation page shown before anything is deleted or ended.

Delete and end actions only change data on POST. A GET request (for example
following the "Delete" link) shows this page with a POST form and a CSRF
token, so nothing is removed without the user confirming, and it works the
same with or without JavaScript.
"""

from django.shortcuts import render


def render_confirm(request, *, title, question, cancel_url, details=None, button="Delete", danger=True):
    return render(
        request,
        "billing/confirm.html",
        {
            "title": title,
            "question": question,
            "details": details or [],
            "button": button,
            "danger": danger,
            "cancel_url": cancel_url,
        },
    )
