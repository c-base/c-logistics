from django.contrib import admin
from django.db.models import Count
from reversion.admin import VersionAdmin

from .models import Crate, CrateTemplate, CrateType, Item, Location, Photo, Tag, TemplateItem


class ItemInline(admin.TabularInline):
    model = Item
    extra = 1


@admin.register(Crate)
class CrateAdmin(VersionAdmin):
    list_display = ['name', 'code', 'crate_type', 'location', 'needs_attention', 'updated_at']
    list_filter = ['needs_attention', 'tags', 'crate_type', 'location', 'responsible']
    search_fields = ['name', 'code', 'description', 'items__name']
    readonly_fields = ['code', 'attention_reminded_at']
    filter_horizontal = ['responsible', 'tags']
    inlines = [ItemInline]

    def has_delete_permission(self, request, obj=None):
        # /dev/null stays; this also stops "delete selected" when it is among the chosen ones
        if obj is not None and obj.is_dev_null:
            return False
        return super().has_delete_permission(request, obj)


admin.site.register(Location)


class TemplateItemInline(admin.TabularInline):
    model = TemplateItem
    extra = 1


@admin.register(CrateTemplate)
class CrateTemplateAdmin(admin.ModelAdmin):
    list_display = ['label', 'name', 'crate_type', 'location']
    filter_horizontal = ['responsible', 'tags']
    inlines = [TemplateItemInline]


@admin.register(CrateType)
class CrateTypeAdmin(admin.ModelAdmin):
    list_display = ['__str__', 'name', 'length_mm', 'width_mm', 'height_mm', 'color', 'crate_count']
    list_filter = ['name', 'color']

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(crate_count=Count('crates'))

    @admin.display(description='Crates', ordering='crate_count')
    def crate_count(self, crate_type):
        return crate_type.crate_count


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    list_display = ['__str__', 'scope', 'value', 'crate_count']
    list_filter = ['scope']
    search_fields = ['scope', 'value']

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(crate_count=Count('crates'))

    @admin.display(description='Crates', ordering='crate_count')
    def crate_count(self, tag):
        return tag.crate_count


@admin.register(Photo)
class PhotoAdmin(admin.ModelAdmin):
    list_display = ['__str__', 'crate', 'uploaded_by', 'created_at']
    readonly_fields = ['image', 'thumbnail', 'uploaded_by']
