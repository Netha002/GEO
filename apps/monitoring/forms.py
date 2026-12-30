"""Monitoring trigger and weekly schedule configuration forms."""
from django import forms
from apps.monitoring.models import MonitoringSchedule, ProviderExecution


class StartMonitoringForm(forms.Form):
    platforms = forms.MultipleChoiceField(
        choices=ProviderExecution.PLATFORM_CHOICES,
        initial=[ProviderExecution.PLATFORM_GEMINI],
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )
    notes = forms.CharField(
        required=False,
        max_length=300,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Optional run note (e.g. Post-update check)"}),
    )

    def __init__(self, *args, available_platforms=None, **kwargs):
        super().__init__(*args, **kwargs)
        if available_platforms is not None:
            allowed = {str(p).strip().lower() for p in available_platforms}
            self.fields["platforms"].choices = [
                (val, lbl) for val, lbl in ProviderExecution.PLATFORM_CHOICES if val in allowed
            ]


class MonitoringScheduleForm(forms.ModelForm):
    FREQUENCY_OPTIONS = [
        (1, "Daily"),
        (3, "Every 3 Days"),
        (7, "Weekly"),
        (14, "Every 2 Weeks"),
        (30, "Monthly"),
    ]

    enabled_platforms = forms.MultipleChoiceField(
        choices=ProviderExecution.PLATFORM_CHOICES,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )
    preferred_local_hour = forms.TypedChoiceField(
        choices=MonitoringSchedule.LOCAL_HOUR_CHOICES,
        coerce=int,
        required=False,
        label="Preferred Time (Your Timezone)",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    run_hour_utc = forms.IntegerField(required=False, widget=forms.HiddenInput())

    class Meta:
        model = MonitoringSchedule
        fields = ("is_enabled", "frequency_days", "preferred_weekday", "preferred_local_hour", "run_hour_utc", "enabled_platforms")

    def __init__(self, *args, available_platforms=None, min_frequency_days: int | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        if available_platforms is not None:
            allowed = {str(p).strip().lower() for p in available_platforms}
            self.fields["enabled_platforms"].choices = [
                (val, lbl) for val, lbl in ProviderExecution.PLATFORM_CHOICES if val in allowed
            ]
        freq_choices = [
            (days, lbl)
            for days, lbl in self.FREQUENCY_OPTIONS
            if min_frequency_days is None or days >= int(min_frequency_days)
        ]
        if not freq_choices:
            freq_choices = [(max(7, int(min_frequency_days or 7)), f"Every {max(7, int(min_frequency_days or 7))} Days")]
        current_freq = getattr(self.instance, "frequency_days", None)
        if current_freq and all(days != current_freq for days, _ in freq_choices):
            freq_choices.append((current_freq, f"Every {current_freq} Days"))
            freq_choices.sort(key=lambda x: x[0])
        self.fields["frequency_days"].widget = forms.Select(choices=freq_choices, attrs={"class": "form-select"})
        for name, field in self.fields.items():
            if name in ("enabled_platforms", "run_hour_utc"):
                continue
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "form-check-input")
            elif isinstance(field.widget, forms.Select):
                field.widget.attrs.setdefault("class", "form-select")
            else:
                field.widget.attrs.setdefault("class", "form-control")

    def clean_preferred_local_hour(self):
        val = self.cleaned_data.get("preferred_local_hour")
        if val in (None, ""):
            return getattr(self.instance, "preferred_local_hour", 6) or 6
        return max(0, min(23, int(val)))

    def clean_run_hour_utc(self):
        val = self.cleaned_data.get("run_hour_utc")
        if val in (None, ""):
            return getattr(self.instance, "run_hour_utc", 3) or 3
        return max(0, min(23, int(val)))
