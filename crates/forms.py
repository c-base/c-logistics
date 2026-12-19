from django import forms

from django.db import transaction
from django.db.models import Case, When

from members.models import Member

from .models import Crate, CrateTemplate, CrateType, Item, Tag, TemplateItem


class BootstrapFormMixin:
    """Gives forms Bootstrap 5 markup: classes on the fields, a custom field template."""

    template_name = 'forms/bootstrap.html'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple, forms.RadioSelect)):
                continue
            css_class = 'form-select' if isinstance(widget, forms.Select) else 'form-control'
            widget.attrs['class'] = f"{widget.attrs.get('class', '')} {css_class}".strip()


class ResponsibleWidget(forms.CheckboxSelectMultiple):
    """A few members as checkboxes, all others via a search field below."""

    template_name = 'crates/widgets/responsible.html'
    # Managers may reserve members who have never logged in.
    can_add = False

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        context['widget']['can_add'] = self.can_add
        return context


class CrateForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Crate
        fields = ['name', 'description', 'crate_type', 'responsible', 'location', 'tags', 'needs_attention', 'attention_note']
        widgets = {
            'description': forms.Textarea(attrs={'rows': 3}),
            'attention_note': forms.Textarea(attrs={'rows': 2}),
            'responsible': ResponsibleWidget,
            'tags': forms.CheckboxSelectMultiple,
        }

    # How many crates one submit of the form for a new crate may create.
    MAX_COUNT = 50

    def __init__(self, *args, user=None, source=None, batch=False, **kwargs):
        super().__init__(*args, **kwargs)
        # Creating (see CrateCreateView): the same crate several times, each with its own ID.
        if batch:
            self.fields['count'] = forms.IntegerField(
                label='Anzahl', min_value=1, max_value=self.MAX_COUNT, initial=1, required=False,
                help_text='Mehr als 1 legt mehrere gleiche Crates an, jede mit eigener ID – z. B. für einen Stapel leerer Kisten.',
                # added after BootstrapFormMixin went over the fields, so the class is set here
                widget=forms.NumberInput(attrs={'inputmode': 'numeric', 'class': 'form-control count-field'}),
            )
        # Cloning or starting from a template (see CrateCreateView): the items of
        # the source come along unless unchecked.
        count = source.items.count() if source is not None else 0
        if count:
            what = 'Inhalt der Vorlage übernehmen' if isinstance(source, CrateTemplate) else 'Inhalt mitkopieren'
            self.fields['copy_items'] = forms.BooleanField(
                label=f'{what} ({count} Position{"en" if count != 1 else ""})',
                required=False, initial=True,
            )
            self.order_fields(['name', 'description', 'copy_items'])
        self.unknown = Member.unknown()
        field = self.fields['responsible']
        # "unbecannt" comes first and is selected as long as nobody else is entered.
        own = user.pk if user is not None else None
        members = Member.objects.order_by(
            Case(When(pk=self.unknown.pk, then=0), When(pk=own, then=1), default=2), 'username',
        )
        field.queryset = members
        field.required = False
        field.help_text = 'Ohne Auswahl gilt „unbecannt“.'
        # for the script in the form that keeps the "unbecannt" checkbox in sync
        field.widget.attrs['data-unknown'] = self.unknown.pk
        # All members are valid, but only "unbecannt", oneself and the ones already
        # chosen are shown as checkboxes. All others are added via the search.
        shown = {self.unknown.pk, own, *self._selected_members()}
        field.widget.choices = [(member.pk, member.label) for member in members.filter(pk__in=shown - {None})]
        field.widget.can_add = bool(user is not None and user.is_manager)

        crate_type = self.fields['crate_type']
        crate_type.empty_label = 'Typ wählen …'
        crate_type.help_text = f'Passt keiner, nimm {CrateType.CUSTOM_NAME}. Neue Typen legt ein Admin an.'
        # so that the special case exists before the first crate needs it
        CrateType.custom()

        tags = self.fields['tags']
        tags.help_text = 'Pro Bereich ein Tag: Ein neues ersetzt das bisherige desselben Bereichs. ' + (
            'Neue Tags legst du unter „Tags verwalten“ an.' if user is not None and user.is_manager
            else 'Fehlt ein Tag? Manager können neue anlegen.'
        )

        location = self.fields['location']
        location.empty_label = 'kein Lagerort'
        location.help_text = (
            'Neue Lagerorte legst du unter „lagerorte“ in der Navigation an.' if user is not None and user.is_manager
            else 'Fehlt ein Lagerort? Manager können neue anlegen.'
        )

        # Opening the form puts the cursor into its topmost field.
        next(iter(self.fields.values())).widget.attrs['autofocus'] = True

    def _selected_members(self):
        """The IDs of the chosen members: from the input, else from the crate, else the initial value."""
        if self.is_bound:
            name = self.add_prefix('responsible')
            values = self.fields['responsible'].widget.value_from_datadict(self.data, self.files, name) or []
            return {int(value) for value in values if str(value).isdecimal()}
        if self.instance.pk:
            return set(self.instance.responsible.values_list('pk', flat=True))
        return {getattr(member, 'pk', member) for member in self.initial.get('responsible', [])}

    def clean_tags(self):
        """At most one tag per scope; the picker in the form replaces, this catches the rest."""
        tags = self.cleaned_data['tags']
        clashing = Tag.clashing(tags)
        if clashing:
            raise forms.ValidationError(
                f'Pro Bereich geht nur ein Tag. Bitte entscheiden: {", ".join(str(tag) for tag in clashing)}.'
            )
        return tags

    def clean_responsible(self):
        """"unbecannt" applies exactly when no member is responsible."""
        known = [member for member in self.cleaned_data['responsible'] if member.pk != self.unknown.pk]
        return known or [self.unknown]


class CrateTemplateForm(CrateForm):
    """A template has the fields of a crate that can be decided in advance, and a name of its own."""

    class Meta(CrateForm.Meta):
        model = CrateTemplate
        fields = ['label', 'name', 'description', 'crate_type', 'responsible', 'location', 'tags']

    # The items are not form fields: the page posts one row per item as
    # item_quantity, item_name and item_note (see template_form.html), and
    # saving replaces the items of the template by these rows.
    ITEM_FIELDS = ('quantity', 'name', 'note')

    def __init__(self, *args, items=None, **kwargs):
        """`items` are the rows a new template starts with, e.g. those of a crate."""
        super().__init__(*args, **kwargs)
        if self.is_bound:
            columns = [self.data.getlist(f'item_{field}') for field in self.ITEM_FIELDS]
            rows = [dict(zip(self.ITEM_FIELDS, (value.strip() for value in values))) for values in zip(*columns)]
            # A row without name and note is an empty one; its quantity is just the preset.
            self.item_rows = [row for row in rows if row['name'] or row['note']]
        else:
            if self.instance.pk:
                items = self.instance.items.all()
            self.item_rows = [{field: getattr(item, field) for field in self.ITEM_FIELDS} for item in items or []]

    def clean(self):
        cleaned = super().clean()
        self.cleaned_items = []
        for row in self.item_rows:
            form = TemplateItemForm({**row, 'quantity': row['quantity'] or 1})
            if form.is_valid():
                self.cleaned_items.append(form.cleaned_data)
            else:
                row['errors'] = [f'{form.fields[name].label}: {error}' for name, errors in form.errors.items() for error in errors]
        if any('errors' in row for row in self.item_rows):
            self.add_error(None, 'Bitte den Inhalt prüfen.')
        return cleaned

    def save(self, commit=True):
        if not commit:
            raise NotImplementedError('A template is saved together with its items.')
        with transaction.atomic():
            template = super().save()
            template.items.all().delete()
            TemplateItem.objects.bulk_create(TemplateItem(template=template, **item) for item in self.cleaned_items)
        return template


class TemplateItemForm(forms.ModelForm):
    """Checks one row of items in CrateTemplateForm."""

    class Meta:
        model = TemplateItem
        fields = ['name', 'quantity', 'note']


class ItemForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Item
        fields = ['name', 'quantity', 'note']
