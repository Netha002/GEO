from django.contrib import admin
from apps.reports.models import MonthlyReport


@admin.register(MonthlyReport)
class MonthlyReportAdmin(admin.ModelAdmin):
    list_display = ("business", "report_year", "report_month", "status", "generated_at")
    list_filter = ("status", "report_year", "report_month")
