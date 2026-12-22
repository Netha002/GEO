"""Monthly GEO PDF report generation form."""
import calendar
from django import forms
from django.utils import timezone


class GenerateMonthlyReportForm(forms.Form):
    report_year = forms.IntegerField(
        min_value=2024,
        max_value=2035,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    report_month = forms.ChoiceField(
        choices=[(i, calendar.month_name[i]) for i in range(1, 13)],
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        self.fields["report_year"].initial = today.year
        self.fields["report_month"].initial = today.month
