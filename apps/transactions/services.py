"""Dashboard aggregation, PDF receipt generation, and ledger-reconciled CSV/PDF statements (FR-21, FR-23)."""
import calendar
import csv
import io
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from apps.accounts.services import current_pay_cycle, next_expected_salary_date, onboarding_status
from apps.core.money import format_minor
from apps.ledger.models import JournalLine, LedgerAccount
from apps.ledger.services import get_balance, get_user_salary_balance, get_wallet_balance
from apps.payments.models import SalaryAccount, SalaryPayment
from apps.splits.models import SplitExecution
from apps.transactions.models import FinancialTransaction
from apps.wallets.models import Wallet


def build_dashboard(user, *, date_from: date | None = None, date_to: date | None = None) -> dict:
    tz = ZoneInfo(user.timezone or settings.TIME_ZONE)
    local_today = timezone.now().astimezone(tz).date()

    if not date_from or not date_to:
        last_day = calendar.monthrange(local_today.year, local_today.month)[1]
        date_from = date(local_today.year, local_today.month, 1)
        date_to = date(local_today.year, local_today.month, last_day)
        period_label = local_today.strftime("%B %Y")
    else:
        period_label = f"{date_from.isoformat()} to {date_to.isoformat()}"

    start_dt = datetime.combine(date_from, time.min, tzinfo=tz)
    end_dt = datetime.combine(date_to, time.max, tzinfo=tz)

    sa = SalaryAccount.objects.select_related("ledger_account").filter(user=user).first()
    salary_bal = get_balance(sa.ledger_account) if sa else get_user_salary_balance(user)

    period_txns = FinancialTransaction.objects.filter(user=user, created_at__gte=start_dt, created_at__lte=end_dt)
    salary_received = int(
        period_txns.filter(
            type=FinancialTransaction.Type.SALARY_RECEIVED, status=FinancialTransaction.Status.SUCCESS
        ).aggregate(s=Coalesce(Sum("amount_minor"), 0))["s"]
    )
    allocated_wallets = int(
        period_txns.filter(
            type=FinancialTransaction.Type.WALLET_ALLOCATION, status=FinancialTransaction.Status.SUCCESS
        ).aggregate(s=Coalesce(Sum("amount_minor"), 0))["s"]
    )
    transferred_benef = int(
        period_txns.filter(
            type=FinancialTransaction.Type.BENEFICIARY_TRANSFER, status=FinancialTransaction.Status.SUCCESS
        ).aggregate(s=Coalesce(Sum("amount_minor"), 0))["s"]
    )
    pending_outflows = int(
        FinancialTransaction.objects.filter(
            user=user,
            type=FinancialTransaction.Type.BENEFICIARY_TRANSFER,
            status__in=[FinancialTransaction.Status.PENDING, FinancialTransaction.Status.RETRYING],
        ).aggregate(s=Coalesce(Sum("amount_minor"), 0))["s"]
    )

    wallets_qs = list(Wallet.objects.filter(user=user, is_archived=False))
    wallet_summaries = []
    total_wallet_balance = 0
    for w in wallets_qs:
        wb = get_wallet_balance(w)
        total_wallet_balance += wb
        progress = min((wb * 10_000) // w.target_amount_minor, 10_000) if w.target_amount_minor else None
        wallet_summaries.append(
            {
                "id": str(w.id),
                "name": w.name,
                "category": w.category,
                "balance_minor": wb,
                "target_amount_minor": w.target_amount_minor,
                "target_progress_bps": progress,
                "currency": w.currency,
            }
        )

    cycle = current_pay_cycle(user)
    received_this_cycle = SalaryPayment.objects.filter(
        user=user, pay_cycle=cycle, status=SalaryPayment.Status.CONFIRMED
    ).exists()
    has_unallocated = SalaryPayment.objects.filter(
        user=user, status=SalaryPayment.Status.CONFIRMED, split_status=SalaryPayment.SplitStatus.UNPROCESSED
    ).exists()

    ob = onboarding_status(user)
    prompts = []
    if not ob["profile_complete"]:
        prompts.append("complete_profile")
    if ob["kyc_status"] != "approved":
        prompts.append("complete_kyc")
    elif ob["salary_account_status"] != "active":
        prompts.append("provision_salary_account")
    if not user.expected_salary_day:
        prompts.append("set_expected_salary_date")

    nxt = next_expected_salary_date(user.expected_salary_day, today=local_today)

    from apps.splits.serializers import SplitExecutionSummarySerializer
    from apps.transactions.serializers import FinancialTransactionSerializer

    recent_execs = SplitExecution.objects.filter(user=user)[:5]
    recent_txns = FinancialTransaction.objects.filter(user=user)[:10]

    return {
        "currency": settings.CURRENCY,
        "verification": {
            "kyc_status": ob["kyc_status"],
            "financial_actions_unlocked": ob["financial_actions_unlocked"],
            "next_step": ob["next_step"],
        },
        "salary_account": (
            {
                "status": sa.status,
                "bank_name": sa.bank_name,
                "account_name": sa.account_name,
                "account_number": sa.account_number,
                "balance_minor": salary_bal,
                "currency": sa.currency,
            }
            if sa
            else {
                "status": "not_provisioned",
                "bank_name": "",
                "account_name": "",
                "account_number": "",
                "balance_minor": salary_bal,
                "currency": settings.CURRENCY,
            }
        ),
        "period": {"label": period_label, "from": date_from.isoformat(), "to": date_to.isoformat()},
        "salary_received_minor": salary_received,
        "allocated_to_wallets_minor": allocated_wallets,
        "transferred_to_beneficiaries_minor": transferred_benef,
        "total_allocated_minor": allocated_wallets + transferred_benef,
        "total_wallet_balance_minor": total_wallet_balance,
        "remaining_salary_minor": salary_bal,
        "pending_outflows_minor": pending_outflows,
        "next_expected_salary_date": nxt.isoformat() if nxt else None,
        "next_expected_split_date": nxt.isoformat() if nxt else None,
        "expected_date_label": "expected",
        "salary_status": "received" if received_this_cycle else "awaited",
        "run_now_available": bool(ob["financial_actions_unlocked"] and has_unallocated),
        "wallets": wallet_summaries,
        "recent_executions": SplitExecutionSummarySerializer(recent_execs, many=True).data,
        "recent_transactions": FinancialTransactionSerializer(recent_txns, many=True).data,
        "prompts": prompts,
    }


def render_receipt_pdf(txn: FinancialTransaction) -> bytes:
    """Render an authoritative PDF transaction receipt (FR-23)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    y = height - 30 * mm

    c.setFont("Helvetica-Bold", 18)
    c.drawString(25 * mm, y, "PaySplit Transaction Receipt")
    y -= 8 * mm
    c.setStrokeColor(colors.HexColor("#1f2937"))
    c.line(25 * mm, y, width - 25 * mm, y)
    y -= 12 * mm

    rows = [
        ("Transaction Reference", txn.reference),
        ("Status", txn.get_status_display()),
        ("Transaction Type", txn.get_type_display()),
        ("Amount", format_minor(txn.amount_minor, txn.currency)),
        ("Fee", format_minor(txn.fee_minor, txn.currency)),
        ("Date (UTC)", txn.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")),
        ("Source", txn.source_label),
        ("Destination", txn.destination_label),
        ("Description", txn.description),
        ("Split Rule", txn.split_rule_name or "-"),
        ("Provider Reference", txn.provider_reference or "-"),
    ]
    for label, value in rows:
        c.setFont("Helvetica-Bold", 10)
        c.drawString(25 * mm, y, f"{label}:")
        c.setFont("Helvetica", 10)
        c.drawString(75 * mm, y, str(value)[:80])
        y -= 8 * mm

    y -= 10 * mm
    c.setFont("Helvetica-Oblique", 8)
    c.setFillColor(colors.grey)
    c.drawString(25 * mm, y, "Generated from PaySplit authoritative double-entry ledger records.")
    c.showPage()
    c.save()
    return buf.getvalue()


def compute_statement_data(user, *, date_from: date, date_to: date) -> dict:
    """Compute statement totals strictly from user ledger lines so opening + inflows - outflows == closing (FR-23)."""
    tz = ZoneInfo(user.timezone or settings.TIME_ZONE)
    start_dt = datetime.combine(date_from, time.min, tzinfo=tz)
    end_dt = datetime.combine(date_to, time.max, tzinfo=tz)

    user_accts = list(LedgerAccount.objects.filter(user=user))
    opening_balance = sum(get_balance(a, before=start_dt) for a in user_accts)
    closing_balance = sum(get_balance(a, up_to=end_dt) for a in user_accts)

    period_lines = JournalLine.objects.select_related("entry").filter(
        account__in=user_accts,
        created_at__gte=start_dt,
        created_at__lte=end_dt,
    )
    # Exclude purely internal user-to-user movements when computing net external inflows/outflows
    external_lines = period_lines.exclude(entry__kind__in=["wallet_allocation", "wallet_to_salary"])
    ext_agg = external_lines.aggregate(
        inflows=Coalesce(Sum("credit_minor"), 0),
        outflows=Coalesce(Sum("debit_minor"), 0),
    )
    total_inflows = int(ext_agg["inflows"])
    total_outflows = int(ext_agg["outflows"])

    txns = list(
        FinancialTransaction.objects.filter(
            user=user,
            created_at__gte=start_dt,
            created_at__lte=end_dt,
        ).order_by("created_at")
    )

    return {
        "user_name": user.full_name,
        "user_email": user.email,
        "currency": settings.CURRENCY,
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "opening_balance_minor": opening_balance,
        "total_inflows_minor": total_inflows,
        "total_outflows_minor": total_outflows,
        "closing_balance_minor": closing_balance,
        "reconciled": (opening_balance + total_inflows - total_outflows == closing_balance),
        "transactions": txns,
    }


def render_statement_csv(stmt: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["PaySplit Account Statement"])
    w.writerow(["Account Holder", stmt["user_name"], "Email", stmt["user_email"]])
    w.writerow(["Period", f"{stmt['date_from']} to {stmt['date_to']}", "Currency", stmt["currency"]])
    w.writerow(["Opening Balance (minor)", stmt["opening_balance_minor"], format_minor(stmt["opening_balance_minor"], stmt["currency"])])
    w.writerow(["Total Inflows (minor)", stmt["total_inflows_minor"], format_minor(stmt["total_inflows_minor"], stmt["currency"])])
    w.writerow(["Total Outflows (minor)", stmt["total_outflows_minor"], format_minor(stmt["total_outflows_minor"], stmt["currency"])])
    w.writerow(["Closing Balance (minor)", stmt["closing_balance_minor"], format_minor(stmt["closing_balance_minor"], stmt["currency"])])
    w.writerow([])
    w.writerow(["Date (UTC)", "Reference", "Type", "Status", "Source", "Destination", "Amount (minor)", "Amount", "Fee (minor)", "Description"])
    for t in stmt["transactions"]:
        w.writerow(
            [
                t.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                t.reference,
                t.type,
                t.status,
                t.source_label,
                t.destination_label,
                t.amount_minor,
                format_minor(t.amount_minor, t.currency),
                t.fee_minor,
                t.description,
            ]
        )
    return buf.getvalue()


def render_statement_pdf(stmt: dict) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    y = height - 25 * mm

    c.setFont("Helvetica-Bold", 16)
    c.drawString(20 * mm, y, "PaySplit Account Statement")
    y -= 7 * mm
    c.setFont("Helvetica", 9)
    c.drawString(20 * mm, y, f"Holder: {stmt['user_name']} ({stmt['user_email']})   |   Period: {stmt['date_from']} to {stmt['date_to']}")
    y -= 8 * mm

    cur = stmt["currency"]
    c.setFont("Helvetica-Bold", 9)
    c.drawString(
        20 * mm,
        y,
        f"Opening: {format_minor(stmt['opening_balance_minor'], cur)}   "
        f"Inflows: {format_minor(stmt['total_inflows_minor'], cur)}   "
        f"Outflows: {format_minor(stmt['total_outflows_minor'], cur)}   "
        f"Closing: {format_minor(stmt['closing_balance_minor'], cur)}",
    )
    y -= 6 * mm
    c.line(20 * mm, y, width - 20 * mm, y)
    y -= 6 * mm

    c.setFont("Helvetica-Bold", 8)
    c.drawString(20 * mm, y, "Date")
    c.drawString(48 * mm, y, "Reference")
    c.drawString(82 * mm, y, "Type")
    c.drawString(115 * mm, y, "Status")
    c.drawString(138 * mm, y, "Amount")
    y -= 5 * mm

    c.setFont("Helvetica", 8)
    for t in stmt["transactions"]:
        if y < 22 * mm:
            c.showPage()
            y = height - 25 * mm
            c.setFont("Helvetica", 8)
        c.drawString(20 * mm, y, t.created_at.strftime("%Y-%m-%d %H:%M"))
        c.drawString(48 * mm, y, t.reference[:22])
        c.drawString(82 * mm, y, t.type[:20])
        c.drawString(115 * mm, y, t.status)
        c.drawString(138 * mm, y, format_minor(t.amount_minor, t.currency))
        y -= 5 * mm

    c.showPage()
    c.save()
    return buf.getvalue()
