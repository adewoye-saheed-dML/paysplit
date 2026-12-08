from django.contrib import admin

from apps.ledger.models import JournalEntry, JournalLine, LedgerAccount


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LedgerAccount)
class LedgerAccountAdmin(ReadOnlyAdmin):
    list_display = ("code", "kind", "user", "currency", "created_at")
    list_filter = ("kind", "currency")
    search_fields = ("code", "user__email")


class JournalLineInline(admin.TabularInline):
    model = JournalLine
    extra = 0
    can_delete = False
    readonly_fields = ("account", "debit_minor", "credit_minor", "created_at")


@admin.register(JournalEntry)
class JournalEntryAdmin(ReadOnlyAdmin):
    list_display = ("reference", "kind", "memo", "created_at")
    list_filter = ("kind",)
    search_fields = ("reference", "memo")
    inlines = [JournalLineInline]
