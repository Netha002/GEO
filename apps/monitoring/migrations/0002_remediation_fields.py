from django.db import migrations, models
from django.db.models import Q


def classify_legacy_citations(apps, schema_editor):
    """Safely classify pre-existing Citation rows without deleting or falsely promoting unknown records.

    Original storage rules before methodology v1.1.0:
    - `source_type == 'url_citation'`: always originated from explicit OpenAI `url_citation` annotations -> True.
    - `source_type == 'search_source'`: always originated from un-cited OpenAI `web_search_call.action.sources` -> False.
    - `source_type == 'grounding_chunk'`:
        * if `snippet` is non-empty, a `grounding_supports` segment existed -> True (has_supporting_segment=True).
        * if `snippet` is empty, historical metadata does not prove support -> None (legacy/unknown).
    - any other legacy value (e.g. `'annotation'` or unknown) -> None (legacy/unknown).
    """
    Citation = apps.get_model("monitoring", "Citation")

    # 1. Explicit OpenAI url_citation annotations
    Citation.objects.filter(source_type="url_citation").update(is_explicit_citation=True)
    Citation.objects.filter(source_type="url_citation").exclude(snippet="").update(
        has_supporting_segment=True
    )

    # 2. Un-cited OpenAI web search consulted sources
    Citation.objects.filter(source_type="search_source").update(
        is_explicit_citation=False,
        has_supporting_segment=False,
    )

    # 3. Gemini grounding chunks WITH non-empty supporting segment text
    Citation.objects.filter(source_type="grounding_chunk").exclude(snippet="").update(
        is_explicit_citation=True,
        has_supporting_segment=True,
    )

    # 4. Gemini grounding chunks WITHOUT snippet & any other legacy/unknown source_type stay NULL (legacy/unknown)
    Citation.objects.filter(source_type="grounding_chunk", snippet="").update(
        is_explicit_citation=None,
        has_supporting_segment=False,
    )
    Citation.objects.exclude(
        source_type__in=["url_citation", "search_source", "grounding_chunk"]
    ).update(
        is_explicit_citation=None,
        has_supporting_segment=False,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="providerexecution",
            name="locked_at",
            field=models.DateTimeField(
                blank=True,
                db_index=True,
                help_text="Timestamp when a worker claimed this execution to prevent duplicate concurrent processing.",
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="citation",
            name="is_explicit_citation",
            field=models.BooleanField(
                blank=True,
                db_index=True,
                default=None,
                help_text=(
                    "True for verified explicit answer citations (OpenAI url_citation or Gemini supported grounding chunk); "
                    "False for retrieved-only search sources; None for legacy records where citation status is unknown."
                ),
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="citation",
            name="has_supporting_segment",
            field=models.BooleanField(
                default=False,
                help_text="True when provider metadata links this source to a specific supporting answer segment.",
            ),
        ),
        migrations.AddField(
            model_name="citation",
            name="chunk_index",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="citation",
            name="source_type",
            field=models.CharField(default="url_citation", max_length=40),
        ),
        migrations.RunPython(classify_legacy_citations, migrations.RunPython.noop),
        migrations.AddIndex(
            model_name="citation",
            index=models.Index(
                fields=["monitoring_run", "is_explicit_citation"],
                name="monitoring__cit_run_exp_idx",
            ),
        ),
        migrations.AddField(
            model_name="brandmention",
            name="appearance_order",
            field=models.PositiveSmallIntegerField(
                blank=True,
                help_text="1-based order in which this brand first appeared in the answer text.",
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="brandmention",
            name="position_type",
            field=models.CharField(
                choices=[
                    ("explicit_rank", "Explicit Numbered Rank"),
                    ("bullet_order", "Bullet List Order"),
                    ("appearance_order", "Prose Appearance Order"),
                    ("none", "None"),
                ],
                default="none",
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="brandmention",
            name="confidence",
            field=models.FloatField(default=0.7),
        ),
        migrations.AlterField(
            model_name="brandmention",
            name="position",
            field=models.PositiveSmallIntegerField(
                blank=True,
                help_text="Explicit numbered AI ranking only (e.g. 1, 2, 3 in a numbered list). Never populated from prose appearance order.",
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="apiusagelog",
            name="attempt_number",
            field=models.PositiveSmallIntegerField(
                default=1,
                help_text="Execution attempt number for exact-once usage accounting per attempt.",
            ),
        ),
        migrations.AddConstraint(
            model_name="apiusagelog",
            constraint=models.UniqueConstraint(
                condition=Q(execution__isnull=False),
                fields=("execution", "attempt_number"),
                name="uniq_usage_log_exec_attempt",
            ),
        ),
    ]
