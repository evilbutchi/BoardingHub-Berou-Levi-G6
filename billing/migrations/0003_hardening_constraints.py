# Hardening (PD3): extra database constraints for rooms and bills.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0002_readings_bills_payments"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="room",
            constraint=models.CheckConstraint(
                condition=models.Q(("room_number", ""), _negated=True),
                name="room_number_not_blank",
            ),
        ),
        migrations.AddConstraint(
            model_name="bill",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("electricity_amount__gte", 0),
                    ("rent_amount__gte", 0),
                    ("water_amount__gte", 0),
                ),
                name="bill_amounts_not_negative",
            ),
        ),
        migrations.AddConstraint(
            model_name="bill",
            constraint=models.CheckConstraint(
                condition=models.Q(("total_amount__gte", 0)),
                name="bill_total_not_negative",
            ),
        ),
        migrations.AddConstraint(
            model_name="bill",
            constraint=models.CheckConstraint(
                condition=models.Q(("due_date__gt", models.F("billing_month"))),
                name="bill_due_after_billing_month",
            ),
        ),
    ]
