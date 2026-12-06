from django import forms
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils.html import format_html

from .services.equibase_lookup import archived_chart, lookup_identity, reserve_chart


class ChartLookupForm(forms.Form):
    track = forms.ChoiceField(label="Equibase 赛场代码")
    race_number = forms.IntegerField(label="赛日场次", min_value=1, max_value=99)

    def __init__(self, *args, tracks, number, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["track"].choices = [(code, code) for code in tracks]
        self.fields["race_number"].initial = number
        self.bound_number = number

    def clean_race_number(self):
        number = self.cleaned_data["race_number"]
        if self.bound_number and number != self.bound_number:
            raise forms.ValidationError("场次与赛事记录不一致。")
        return number


class EquibaseLookupAdminMixin:
    def get_urls(self):
        name = f"stable_{self.model._meta.model_name}_equibase_lookup"
        return [
            path("<int:object_id>/equibase/", self.admin_site.admin_view(self.equibase_view), name=name)
        ] + super().get_urls()

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if obj and self.has_change_permission(request, obj) and lookup_identity(obj):
            return (*fields, "equibase_lookup_link")
        return fields

    @admin.display(description="缺失赛果")
    def equibase_lookup_link(self, obj):
        url = reverse(f"admin:stable_{obj._meta.model_name}_equibase_lookup", args=[obj.pk])
        return format_html('<a href="{}">Equibase 单场补查</a>', url)

    @transaction.atomic
    def equibase_view(self, request, object_id):
        if request.method not in {"GET", "POST"}:
            return HttpResponseNotAllowed(["GET", "POST"])
        queryset = self.get_queryset(request)
        if request.method == "POST":
            queryset = queryset.select_related(None).select_for_update()
        record = get_object_or_404(queryset, pk=object_id)
        if not self.has_change_permission(request, record):
            raise PermissionDenied
        identity = lookup_identity(record)
        if not identity:
            raise Http404("当前赛事不适用 Equibase 补查。")
        tracks, number = identity
        form = ChartLookupForm(
            request.POST if request.method == "POST" else None, tracks=tracks, number=number
        )
        status = 200
        if request.method == "POST" and form.is_valid():
            try:
                document = archived_chart(record, **form.cleaned_data)
            except ValueError as exc:
                return HttpResponse(str(exc), status=409, content_type="text/plain; charset=utf-8")
            if document is not None:
                return HttpResponse(
                    document,
                    content_type="application/pdf",
                    headers={
                        "Content-Disposition": 'attachment; filename="equibase-chart.pdf"',
                    },
                )
            url, next_allowed = reserve_chart(record=record, user=request.user, **form.cleaned_data)
            if url:
                return HttpResponse(
                    status=303, headers={"Location": url, "Referrer-Policy": "no-referrer"}
                )
            form.add_error(
                None, f"已达到全站补查频率上限。下次可查询时间为 {next_allowed:%Y-%m-%d %H:%M UTC}。"
            )
            status = 429
        return render(
            request,
            "admin/stable/equibase_lookup.html",
            {
                **self.admin_site.each_context(request),
                "opts": self.model._meta,
                "title": "Equibase 单场补查",
                "record": record,
                "form": form,
            },
            status=status,
        )
