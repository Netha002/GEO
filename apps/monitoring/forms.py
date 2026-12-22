"""Monitoring trigger and weekly schedule configuration forms."""
from django import forms
from apps.monitoring.models import MonitoringSchedule, ProviderExecution


class StartMonitoringForm(forms.Form):
    platforms = forms.MultipleChoiceField(
        choices=ProviderExecution.PLATFORM_CHOICES,
        initial=[ProviderExecution.PLATFORM_OPENAI, ProviderExecution.PLATFORM_GEMINI],
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )
    run_async = forms.BooleanField(
        required=False,
        initial=False,
        label="Run in background via Celery worker (uncheck to execute immediately in development)",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    notes = forms.CharField(
        required=False,
        max_length=300,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Optional run note (e.g. Post-SEO update check)"}),
    )


class MonitoringScheduleForm(forms.ModelForm):
    enabled_platforms = forms.MultipleChoiceField(
        choices=ProviderExecution.PLATFORM_CHOICES,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )

    class Meta:
        model = MonitoringSchedule
        fields = ("is_enabled", "frequency_days", "preferred_weekday", "run_hour_utc", "enabled_platforms")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name == "enabled_platforms":
                continue
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "form-check-input")
            elif isinstance(field.widget, forms.Select):
                field.widget.attrs.setdefault("class", "form-select")
            else:
                field.widget.attrs.setdefault("class", "form-control")
