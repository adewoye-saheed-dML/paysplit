from datetime import date, timedelta

from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from drf_spectacular.utils import extend_schema
from rest_framework import exceptions
from rest_framework.generics import ListAPIView
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView


class PDFRenderer(BaseRenderer):
    media_type = "application/pdf"
    format = "pdf"
    charset = None
    render_style = "binary"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return data


class CSVRenderer(BaseRenderer):
    media_type = "text/csv"
    format = "csv"
    charset = "utf-8"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return data

from apps.core.exceptions import Conflict
from apps.core.permissions import IsCustomer
from apps.transactions.models import FinancialTransaction
from apps.transactions.serializers import FinancialTransactionSerializer
from apps.transactions.services import (
    build_dashboard,
    compute_statement_data,
    render_receipt_pdf,
    render_statement_csv,
    render_statement_pdf,
)


def _parse_optional_date(val: str | None, name: str) -> date | None:
    if not val:
        return None
    d = parse_date(val)
    if not d:
        raise exceptions.ValidationError({name: "Use YYYY-MM-DD format."})
    return d


@extend_schema(tags=["Dashboard"], responses={200: dict})
class DashboardView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        date_from = _parse_optional_date(request.query_params.get("from"), "from")
        date_to = _parse_optional_date(request.query_params.get("to"), "to")
        if date_from and date_to and date_from > date_to:
            raise exceptions.ValidationError({"from": "'from' must be on or before 'to'."})
        return Response(build_dashboard(request.user, date_from=date_from, date_to=date_to))


@extend_schema(tags=["Transactions"])
class TransactionListView(ListAPIView):
    permission_classes = [IsCustomer]
    serializer_class = FinancialTransactionSerializer

    def get_queryset(self):
        qs = FinancialTransaction.objects.select_related("split_execution").filter(user=self.request.user)
        p = self.request.query_params
        if p.get("type"):
            qs = qs.filter(type=p["type"])
        if p.get("status"):
            qs = qs.filter(status=p["status"])
        if p.get("wallet"):
            qs = qs.filter(wallet_id=p["wallet"])
        if p.get("beneficiary"):
            qs = qs.filter(beneficiary_id=p["beneficiary"])
        date_from = _parse_optional_date(p.get("from"), "from")
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        date_to = _parse_optional_date(p.get("to"), "to")
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        search = (p.get("search") or "").strip()
        if search:
            qs = qs.filter(Q(reference__icontains=search) | Q(description__icontains=search))
        return qs


@extend_schema(tags=["Transactions"], responses={200: FinancialTransactionSerializer})
class TransactionDetailView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request, reference):
        txn = get_object_or_404(
            FinancialTransaction.objects.select_related("split_execution"),
            reference=reference,
            user=request.user,
        )
        return Response(FinancialTransactionSerializer(txn).data)


@extend_schema(tags=["Transactions"], responses={200: dict})
class TransactionReceiptView(APIView):
    permission_classes = [IsCustomer]
    renderer_classes = [JSONRenderer, PDFRenderer]

    def get(self, request, reference):
        txn = get_object_or_404(
            FinancialTransaction.objects.select_related("split_execution"),
            reference=reference,
            user=request.user,
        )
        if txn.status != FinancialTransaction.Status.SUCCESS:
            raise Conflict("Receipts are only available for completed transactions.", code="receipt_unavailable")

        fmt = (request.query_params.get("format") or "json").lower()
        if fmt == "pdf":
            pdf = render_receipt_pdf(txn)
            resp = HttpResponse(pdf, content_type="application/pdf")
            resp["Content-Disposition"] = f'attachment; filename="receipt-{txn.reference}.pdf"'
            return resp

        return Response(
            {
                "reference": txn.reference,
                "type": txn.type,
                "status": txn.status,
                "amount_minor": txn.amount_minor,
                "fee_minor": txn.fee_minor,
                "currency": txn.currency,
                "source": txn.source_label,
                "destination": txn.destination_label,
                "description": txn.description,
                "split_rule": txn.split_rule_name,
                "provider_reference": txn.provider_reference,
                "date": txn.created_at.isoformat(),
            }
        )


@extend_schema(tags=["Transactions"], responses={200: dict})
class StatementDownloadView(APIView):
    permission_classes = [IsCustomer]
    renderer_classes = [CSVRenderer, PDFRenderer, JSONRenderer]

    def get(self, request):
        today = timezone.localdate()
        date_from = _parse_optional_date(request.query_params.get("from"), "from") or (today - timedelta(days=30))
        date_to = _parse_optional_date(request.query_params.get("to"), "to") or today
        if date_from > date_to:
            raise exceptions.ValidationError({"from": "'from' must be on or before 'to'."})

        stmt = compute_statement_data(request.user, date_from=date_from, date_to=date_to)
        fmt = (request.query_params.get("format") or "csv").lower()

        if fmt == "pdf":
            pdf = render_statement_pdf(stmt)
            resp = HttpResponse(pdf, content_type="application/pdf")
            resp["Content-Disposition"] = f'attachment; filename="statement-{date_from}-{date_to}.pdf"'
            return resp
        if fmt == "json":
            return Response(
                {
                    **{k: v for k, v in stmt.items() if k != "transactions"},
                    "transactions": FinancialTransactionSerializer(stmt["transactions"], many=True).data,
                }
            )

        csv_text = render_statement_csv(stmt)
        resp = HttpResponse(csv_text, content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="statement-{date_from}-{date_to}.csv"'
        return resp
