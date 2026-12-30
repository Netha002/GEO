from django import forms
from apps.growth.models import GrowthTarget, GrowthTask, TaskContentDraft


class GrowthTargetEditForm(forms.ModelForm):
    class Meta:
        model = GrowthTarget
        fields = ("title", "target_value", "target_label", "measurement_period_days", "priority", "explanation", "status")
        widgets = {"explanation": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.Select):
                field.widget.attrs.setdefault("class", "form-select form-select-sm")
            else:
                field.widget.attrs.setdefault("class", "form-control form-control-sm")


class TaskDraftEditForm(forms.ModelForm):
    class Meta:
        model = TaskContentDraft
        fields = ("title", "content", "is_approved_by_customer")
        widgets = {"content": forms.Textarea(attrs={"rows": 10})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "form-check-input")
            else:
                field.widget.attrs.setdefault("class", "form-control form-control-sm")
