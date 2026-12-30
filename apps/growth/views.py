"""Customer Portal views for the GEO Growth Center."""
from __future__ import annotations

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.permissions import customer_required
from apps.businesses.mixins import (
    get_tenant_business,
    resolve_selected_business,
    resolve_validated_post_business,
)
from apps.growth.forms import GrowthTargetEditForm, TaskDraftEditForm
from apps.growth.models import (
    GrowthAssistantThread,
    GrowthRoadmap,
    GrowthTarget,
    GrowthTask,
    TaskContentDraft,
)
from apps.growth.services.assistant_service import ask_growth_assistant
from apps.growth.services.content_assist_service import generate_task_content_draft
from apps.growth.services.context_builder import build_business_growth_context
from apps.growth.services.progress_service import (
    NATURAL_VARIATION_DISCLAIMER,
    build_progress_summary,
    capture_business_baseline,
)
from apps.growth.services.roadmap_service import generate_roadmap
from apps.growth.services.target_service import generate_suggested_targets
from apps.subscriptions.credit_services import InsufficientCreditsError
from config.rate_limit import check_rate_limit


SUGGESTED_ASSISTANT_PROMPTS = [
    "Why is my business not appearing in Gemini?",
    "Why are competitors appearing more frequently?",
    "Why is my website getting Google impressions but fewer clicks?",
    "Which website pages should I improve?",
    "How is my website performing in Google AI Overviews?",
    "How is my business profile performing on Google Maps?",
    "Create a personalised 30-day GEO growth plan.",
    "Has my visibility improved after completing my tasks?",
]


UI_TASK_STATUS_CHOICES = [
    (GrowthTask.STATUS_ACCEPTED, "To Do"),
    (GrowthTask.STATUS_IN_PROGRESS, "In Progress"),
    (GrowthTask.STATUS_COMPLETED, "Completed"),
    (GrowthTask.STATUS_DISMISSED, "Dismissed"),
]

_CATEGORY_DEFAULT_DRAFT = {
    GrowthTask.CAT_GSC: TaskContentDraft.TYPE_META_TAGS,
    GrowthTask.CAT_GBP: TaskContentDraft.TYPE_GBP_CHECKLIST,
    GrowthTask.CAT_GEMINI: TaskContentDraft.TYPE_FAQ,
    GrowthTask.CAT_WEBSITE: TaskContentDraft.TYPE_SERVICE_PAGE,
}


def _ui_status_meta(db_status: str) -> tuple[str, str]:
    """Map database task statuses to the 4 simplified customer-facing labels."""
    if db_status in (GrowthTask.STATUS_ACCEPTED, GrowthTask.STATUS_PLANNED):
        return "todo", "To Do"
    if db_status == GrowthTask.STATUS_IN_PROGRESS:
        return "in_progress", "In Progress"
    if db_status == GrowthTask.STATUS_COMPLETED:
        return "completed", "Completed"
    if db_status == GrowthTask.STATUS_DISMISSED:
        return "dismissed", "Dismissed"
    return "suggested", "Suggested"


@customer_required
def growth_index(request):
    business = resolve_selected_business(request)
    if business:
        return redirect("growth:plan", business_id=business.id)
    return redirect("businesses:list")


@customer_required
def growth_overview(request, business_id: int):
    """Redirect legacy Growth Overview GET route to consolidated Action Plan (404 first)."""
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    return redirect("growth:plan", business_id=business.id)


@customer_required
def growth_plan(request, business_id: int):
    """Consolidated Action Plan: collapsible Goals + separated Suggested Queue + 4-status Tracked Tasks."""
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id

    targets_list = list(GrowthTarget.objects.filter(business=business).order_by("-created_at", "-id"))
    all_tasks = list(GrowthTask.objects.filter(business=business).order_by("-created_at", "-id"))

    suggested_tasks = [t for t in all_tasks if t.status == GrowthTask.STATUS_SUGGESTED]
    tracked_tasks = [t for t in all_tasks if t.status != GrowthTask.STATUS_SUGGESTED]
    for t in tracked_tasks:
        key, lbl = _ui_status_meta(t.status)
        t.ui_status_key = key
        t.ui_status_label = lbl

    raw_filter = (request.GET.get("status") or "").strip().lower()
    filter_map = {"accepted": "todo", "planned": "todo", "todo": "todo", "in_progress": "in_progress", "completed": "completed", "dismissed": "dismissed"}
    status_filter = filter_map.get(raw_filter, "")
    active_tasks = [t for t in tracked_tasks if t.ui_status_key == status_filter] if status_filter else tracked_tasks

    return render(
        request,
        "growth/plan.html",
        {
            "business": business,
            "active_tab": "plan",
            "targets_list": targets_list,
            "targets_open": any(t.status == GrowthTarget.STATUS_SUGGESTED for t in targets_list),
            "suggested_tasks": suggested_tasks,
            "active_tasks": active_tasks,
            "status_filter": status_filter,
            "count_all_tracked": len(tracked_tasks),
            "count_todo": sum(1 for t in tracked_tasks if t.ui_status_key == "todo"),
            "count_in_progress": sum(1 for t in tracked_tasks if t.ui_status_key == "in_progress"),
            "count_completed": sum(1 for t in tracked_tasks if t.ui_status_key == "completed"),
            "count_dismissed": sum(1 for t in tracked_tasks if t.ui_status_key == "dismissed"),
            "disclaimer": NATURAL_VARIATION_DISCLAIMER,
        },
    )


@customer_required
def assistant(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id

    thread_id = request.GET.get("thread")
    thread = None
    if thread_id and thread_id.isdigit():
        thread = GrowthAssistantThread.objects.filter(pk=int(thread_id), business=business, customer=request.user).first()
    if thread is None:
        thread = GrowthAssistantThread.objects.filter(business=business, customer=request.user).order_by("-updated_at").first()

    if request.method == "POST":
        business = resolve_validated_post_business(request, business_id)
        question = (request.POST.get("question") or "").strip()
        if not question:
            messages.warning(request, "Please enter a question for the AI Growth Assistant.")
            return redirect("growth:assistant", business_id=business.id)
        ok_rl, retry_after = check_rate_limit("growth_assistant", str(request.user.id), limit=30, window_seconds=3600)
        if not ok_rl:
            mins = max(1, (retry_after + 59) // 60)
            messages.warning(request, f"Rate limit reached. Please retry in about {mins} minute(s).")
            return redirect("growth:assistant", business_id=business.id)

        if thread is None or request.POST.get("new_thread") == "1":
            thread = GrowthAssistantThread.objects.create(
                business=business,
                customer=request.user,
                title=question[:80],
            )
        try:
            ask_growth_assistant(
                thread=thread,
                business=business,
                customer=request.user,
                question=question,
            )
        except InsufficientCreditsError as exc:
            messages.warning(request, str(exc))
        return redirect(f"{request.path}?thread={thread.id}")

    threads = list(GrowthAssistantThread.objects.filter(business=business, customer=request.user)[:10])
    msgs = list(thread.messages.all()) if thread else []
    ctx = build_business_growth_context(business)
    return render(
        request,
        "growth/assistant.html",
        {
            "business": business,
            "active_tab": "assistant",
            "thread": thread,
            "threads": threads,
            "chat_messages": msgs,
            "suggested_prompts": SUGGESTED_ASSISTANT_PROMPTS,
            "sources_available": ctx["sources_available"],
        },
    )


@customer_required
def targets(request, business_id: int):
    """Redirect legacy Targets GET route to consolidated Action Plan #goals (404 first)."""
    from django.urls import reverse

    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    return redirect(f"{reverse('growth:plan', args=[business.id])}#goals")


@customer_required
@require_POST
def targets_generate(request, business_id: int):
    from django.urls import reverse

    business = resolve_validated_post_business(request, business_id)
    created = generate_suggested_targets(business, request.user)
    if created:
        messages.success(request, f"Generated {len(created)} data-driven goal suggestion(s) from your stored metrics.")
    else:
        messages.info(request, "No new goal suggestions right now — run monitoring or sync Google data, or review existing goals.")
    return redirect(f"{reverse('growth:plan', args=[business.id])}#goals")


@customer_required
@require_POST
def target_action(request, business_id: int, target_id: int):
    from django.urls import reverse

    business = resolve_validated_post_business(request, business_id)
    target = get_object_or_404(GrowthTarget, pk=target_id, business=business)
    action = (request.POST.get("action") or "").strip().lower()
    if action == "accept":
        target.status = GrowthTarget.STATUS_ACCEPTED
        target.save(update_fields=["status", "updated_at"])
        messages.success(request, f"Accepted goal: {target.title}")
    elif action == "reject":
        target.status = GrowthTarget.STATUS_REJECTED
        target.save(update_fields=["status", "updated_at"])
        messages.info(request, f"Rejected goal: {target.title}")
    elif action == "achieve":
        target.status = GrowthTarget.STATUS_ACHIEVED
        target.save(update_fields=["status", "updated_at"])
        messages.success(request, f"Marked goal as achieved: {target.title}")
    elif action == "in_progress":
        target.status = GrowthTarget.STATUS_IN_PROGRESS
        target.save(update_fields=["status", "updated_at"])
        messages.info(request, f"Moved goal to In Progress: {target.title}")
    return redirect(f"{reverse('growth:plan', args=[business.id])}#goals")


@customer_required
def target_edit(request, business_id: int, target_id: int):
    business = get_tenant_business(request.user, business_id)
    target = get_object_or_404(GrowthTarget, pk=target_id, business=business)
    if request.method == "POST":
        business = resolve_validated_post_business(request, business_id)
        target = get_object_or_404(GrowthTarget, pk=target_id, business=business)
        form = GrowthTargetEditForm(request.POST, instance=target)
        if form.is_valid():
            form.save()
            messages.success(request, f"Updated target '{target.title}'.")
            return redirect("growth:targets", business_id=business.id)
    else:
        form = GrowthTargetEditForm(instance=target)
    return render(
        request,
        "growth/target_edit.html",
        {"business": business, "active_tab": "targets", "target": target, "form": form},
    )


@customer_required
def roadmap(request, business_id: int):
    """Redirect legacy Roadmap GET route to consolidated Action Plan #suggested (404 first)."""
    from django.urls import reverse

    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    return redirect(f"{reverse('growth:plan', args=[business.id])}#suggested")


@customer_required
@require_POST
def roadmap_generate(request, business_id: int):
    from django.urls import reverse

    business = resolve_validated_post_business(request, business_id)
    horizon_raw = request.POST.get("horizon_days", "30")
    horizon = 90 if str(horizon_raw) == "90" else 30
    rm = generate_roadmap(business, request.user, horizon_days=horizon)
    messages.success(request, f"Created personalised {horizon}-day plan with {rm.tasks.count()} suggested recommendation(s).")
    return redirect(f"{reverse('growth:plan', args=[business.id])}#suggested")


@customer_required
def tasks(request, business_id: int):
    """Redirect legacy Tasks GET route to consolidated Action Plan #tasks (404 first)."""
    from urllib.parse import urlencode
    from django.urls import reverse

    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    st = (request.GET.get("status") or "").strip()
    qs = f"?{urlencode({'status': st})}" if st else ""
    return redirect(f"{reverse('growth:plan', args=[business.id])}{qs}#tasks")


@customer_required
def task_detail(request, business_id: int, task_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    task = get_object_or_404(GrowthTask, pk=task_id, business=business)
    drafts = list(task.content_drafts.all().order_by("-updated_at"))
    ui_key, ui_label = _ui_status_meta(task.status)
    effective_status_select = (
        GrowthTask.STATUS_ACCEPTED
        if task.status in (GrowthTask.STATUS_SUGGESTED, GrowthTask.STATUS_PLANNED)
        else task.status
    )
    recommended_draft_type = _CATEGORY_DEFAULT_DRAFT.get(task.category, TaskContentDraft.TYPE_SERVICE_PAGE)
    return render(
        request,
        "growth/task_detail.html",
        {
            "business": business,
            "active_tab": "plan",
            "task": task,
            "ui_status_key": ui_key,
            "ui_status_label": ui_label,
            "effective_status_select": effective_status_select,
            "recommended_draft_type": recommended_draft_type,
            "drafts": drafts,
            "draft_types": TaskContentDraft.TYPE_CHOICES,
            "status_choices": UI_TASK_STATUS_CHOICES,
        },
    )


@customer_required
@require_POST
def task_update_status(request, business_id: int, task_id: int):
    from django.urls import reverse

    business = resolve_validated_post_business(request, business_id)
    task = get_object_or_404(GrowthTask, pk=task_id, business=business)
    new_status = (request.POST.get("status") or "").strip()
    if new_status == "todo":
        new_status = GrowthTask.STATUS_ACCEPTED
    valid_statuses = {s[0] for s in GrowthTask.STATUS_CHOICES}
    if new_status not in valid_statuses:
        messages.error(request, "Invalid task status.")
        return redirect("growth:task_detail", business_id=business.id, task_id=task.id)

    change_summary = (request.POST.get("change_summary") or "").strip()
    if change_summary:
        task.change_summary = change_summary

    # Capture baseline BEFORE work starts; never overwrite an existing baseline at completion.
    if new_status in (GrowthTask.STATUS_ACCEPTED, GrowthTask.STATUS_PLANNED, GrowthTask.STATUS_IN_PROGRESS) and not task.baseline_snapshot:
        task.baseline_snapshot = capture_business_baseline(
            business,
            target_page_url=task.target_page_url,
            linked_prompt_ids=task.linked_prompt_ids,
            timing="before_work",
        )
    if new_status == GrowthTask.STATUS_COMPLETED:
        if not task.baseline_snapshot:
            task.baseline_snapshot = capture_business_baseline(
                business,
                target_page_url=task.target_page_url,
                linked_prompt_ids=task.linked_prompt_ids,
                timing="at_completion",
            )
        task.completed_at = timezone.now()

    task.status = new_status
    task.save()
    _, ui_label = _ui_status_meta(new_status)
    messages.success(request, f"Task '{task.title}' moved to {ui_label}.")
    next_url = (request.POST.get("next") or "").strip()
    if next_url in ("plan", "tasks", "roadmap"):
        return redirect(f"{reverse('growth:plan', args=[business.id])}#tasks")
    return redirect("growth:task_detail", business_id=business.id, task_id=task.id)


@customer_required
@require_POST
def task_generate_draft(request, business_id: int, task_id: int):
    business = resolve_validated_post_business(request, business_id)
    task = get_object_or_404(GrowthTask, pk=task_id, business=business)
    draft_type = (request.POST.get("draft_type") or TaskContentDraft.TYPE_SERVICE_PAGE).strip()
    try:
        draft = generate_task_content_draft(task, draft_type, request.user)
        messages.success(request, f"Generated editable draft: {draft.get_draft_type_display()}. Nothing is auto-published.")
    except InsufficientCreditsError as exc:
        messages.warning(request, str(exc))
    return redirect("growth:task_detail", business_id=business.id, task_id=task.id)


@customer_required
def draft_edit(request, business_id: int, draft_id: int):
    business = get_tenant_business(request.user, business_id)
    draft = get_object_or_404(TaskContentDraft, pk=draft_id, business=business)
    if request.method == "POST":
        business = resolve_validated_post_business(request, business_id)
        draft = get_object_or_404(TaskContentDraft, pk=draft_id, business=business)
        form = TaskDraftEditForm(request.POST, instance=draft)
        if form.is_valid():
            form.save()
            messages.success(request, "Saved editable draft. Review and apply changes manually on your website or Google profile.")
            return redirect("growth:task_detail", business_id=business.id, task_id=draft.task_id)
    else:
        form = TaskDraftEditForm(instance=draft)
    return render(
        request,
        "growth/draft_edit.html",
        {"business": business, "active_tab": "tasks", "draft": draft, "form": form},
    )


@customer_required
def progress(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    evaluations = build_progress_summary(business)
    return render(
        request,
        "growth/progress.html",
        {
            "business": business,
            "active_tab": "progress",
            "evaluations": evaluations,
            "disclaimer": NATURAL_VARIATION_DISCLAIMER,
        },
    )
