import re
import uuid

import reversion
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import IntegrityError, models, transaction
from django.urls import reverse

CODE_DIGITS = 4
# /dev/null, the bin: created by a migration, never a real crate.
DEV_NULL_CODE = '0000'
MAX_NUMBER = 16 ** CODE_DIGITS - 1


def format_code(number):
    """Sequential number as a four-digit hex ID, e.g. 26 -> '001A'."""
    return f'{number:0{CODE_DIGITS}X}'


def normalize_code(value):
    """Turns input such as '1a' or '001a' into the stored ID '001A'."""
    return value.upper().zfill(CODE_DIGITS)


class Location(models.Model):
    name = models.CharField('Name', max_length=100, unique=True)
    description = models.TextField('Beschreibung', blank=True)

    class Meta:
        verbose_name = 'Lagerort'
        verbose_name_plural = 'Lagerorte'
        ordering = ['name']

    def __str__(self):
        return self.name


class Tag(models.Model):
    """A tag with a scope, written scope:value – e.g. eva:40c3 or transport:1.

    The scope says what it is about (event, transport …), the value which one.
    A crate carries at most one tag per scope: setting transport:2 takes
    transport:1 away (see Crate.add_tags).
    Tags are a fixed selection: managers create them under "Tags verwalten"
    (or in the admin); on the crates they are only selected.
    """

    PATTERN = re.compile(r'(?P<scope>[\w-]+):(?P<value>[\w.-]+)')

    scope = models.CharField('Bereich', max_length=30)
    value = models.CharField('Wert', max_length=50)

    class Meta:
        verbose_name = 'Tag'
        verbose_name_plural = 'Tags'
        ordering = ['scope', 'value']
        constraints = [models.UniqueConstraint(fields=['scope', 'value'], name='unique_tag')]

    def __str__(self):
        return f'{self.scope}:{self.value}'

    @classmethod
    def parse(cls, text):
        """Splits 'EVA:40c3' into ('eva', '40c3'). Raises ValueError if it is not a tag."""
        match = cls.PATTERN.fullmatch(text.strip().lower())
        if not match:
            raise ValueError(f'„{text}“ ist kein Tag. Tags sehen so aus: bereich:wert, z. B. eva:40c3.')
        scope, value = match['scope'], match['value']
        if len(scope) > 30 or len(value) > 50:
            raise ValueError(f'„{text}“ ist zu lang.')
        return scope, value

    @classmethod
    def parse_many(cls, text):
        """'eva:40c3, Transport:1' becomes [('eva', '40c3'), ('transport', '1')], without duplicates."""
        tags = []
        for word in text.replace(',', ' ').split():
            tag = cls.parse(word)
            if tag not in tags:
                tags.append(tag)
        return tags

    @staticmethod
    def clashing(tags):
        """Those of the tags that share their scope with another one of them, in the given order."""
        tags = list(tags)
        counts = {}
        for tag in tags:
            counts[tag.scope] = counts.get(tag.scope, 0) + 1
        return [tag for tag in tags if counts[tag.scope] > 1]

    @classmethod
    def find(cls, text):
        """The tag for 'eva:40c3', or None if it does not exist."""
        try:
            scope, value = cls.parse(text)
        except ValueError:
            return None
        return cls.objects.filter(scope=scope, value=value).first()


class CrateType(models.Model):
    """A kind of box: name, outer dimensions and colour, e.g. "EUROBOX 600x400x170 grau".

    The crates only choose one of these; the types themselves are kept in the admin.
    CUSTOM, without dimensions, stands for everything that fits no type.
    """

    CUSTOM_NAME = 'CUSTOM'
    # Up to this outer height a full A6 card (105 mm) does not fit on every side.
    LOW_HEIGHT_MM = 170

    name = models.CharField('Bezeichnung', max_length=50, help_text='z. B. EUROBOX oder POSTBOX')
    length_mm = models.PositiveIntegerField('Länge (mm)', null=True, blank=True)
    width_mm = models.PositiveIntegerField('Breite (mm)', null=True, blank=True)
    height_mm = models.PositiveIntegerField('Höhe (mm)', null=True, blank=True)
    color = models.CharField('Farbe', max_length=50, blank=True)

    class Meta:
        verbose_name = 'Typ'
        verbose_name_plural = 'Typen'
        ordering = ['name', 'length_mm', 'width_mm', 'height_mm', 'color']
        constraints = [
            models.UniqueConstraint(
                fields=['name', 'length_mm', 'width_mm', 'height_mm', 'color'], name='unique_crate_type',
            ),
        ]

    def __str__(self):
        return ' '.join(part for part in (self.name, self.dimensions, self.color) if part)

    @property
    def is_low(self):
        """Whether a side may lack the height for a full A6 card; an unknown height counts as low."""
        return self.height_mm is None or self.height_mm <= self.LOW_HEIGHT_MM

    @property
    def dimensions(self):
        """'600x400x170', leaving out what is not known."""
        return 'x'.join(str(value) for value in (self.length_mm, self.width_mm, self.height_mm) if value)

    @classmethod
    def custom(cls):
        """The type for special cases; created on first use."""
        return cls.objects.get_or_create(
            name=cls.CUSTOM_NAME, length_mm=None, width_mm=None, height_mm=None, color='',
        )[0]


class Crate(models.Model):
    code = models.CharField(
        'ID', max_length=CODE_DIGITS, unique=True, editable=False,
        help_text='Fortlaufende Nummer, vierstellig hexadezimal. Steht im NFC-Tag und auf dem Label.',
    )
    name = models.CharField('Bezeichnung', max_length=200)
    description = models.TextField('Beschreibung', blank=True)
    # Never empty on a saved crate: save() falls back to CUSTOM.
    crate_type = models.ForeignKey(
        CrateType, verbose_name='Typ', null=True, on_delete=models.PROTECT, related_name='crates',
    )
    responsible = models.ManyToManyField(
        settings.AUTH_USER_MODEL, verbose_name='Verantwortliche', related_name='crates',
    )
    location = models.ForeignKey(
        Location, verbose_name='Lagerort', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='crates',
    )
    tags = models.ManyToManyField(Tag, verbose_name='Tags', blank=True, related_name='crates')
    needs_attention = models.BooleanField(
        'Needs attention', default=False,
        help_text='Hier stimmt etwas nicht, z. B. ist der Inhalt zu groß für die Kiste.',
    )
    attention_note = models.TextField(
        'Was ist das Problem?', blank=True,
        help_text='Bemerkung zu „Needs attention“. Verschwindet, sobald der Haken herausgenommen wird.',
    )
    attention_reminded_at = models.DateTimeField(
        'Verantwortliche zuletzt erinnert', null=True, blank=True, editable=False,
    )
    created_at = models.DateTimeField('Angelegt', auto_now_add=True)
    updated_at = models.DateTimeField('Geändert', auto_now=True)

    class Meta:
        verbose_name = 'Cargo Crate'
        verbose_name_plural = 'c-base cargo crates'
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'

    @classmethod
    def next_code(cls):
        last = cls.objects.order_by('-code').values_list('code', flat=True).first()
        number = int(last, 16) + 1 if last else 1
        if number > MAX_NUMBER:
            raise OverflowError('Alle vierstelligen Hex-IDs sind vergeben.')
        return format_code(number)

    @property
    def is_dev_null(self):
        return self.code == DEV_NULL_CODE

    def delete(self, *args, **kwargs):
        if self.is_dev_null:
            raise models.ProtectedError(f'{DEV_NULL_CODE} ist /dev/null und lässt sich nicht löschen.', {self})
        return super().delete(*args, **kwargs)

    def save(self, *args, **kwargs):
        # The note belongs to the flag: once the problem is solved, it is obsolete.
        if not self.needs_attention:
            self.attention_note = ''
            # a new problem on the same crate may be reported again right away
            self.attention_reminded_at = None
        if self.crate_type_id is None:
            self.crate_type = CrateType.custom()
        if self.code:
            return super().save(*args, **kwargs)
        # Two crates created at the same time could draw the same number; retry then.
        for attempt in range(5):
            self.code = self.next_code()
            try:
                with transaction.atomic():
                    return super().save(*args, **kwargs)
            except IntegrityError:
                self.code = ''
                if attempt == 4:
                    raise

    def add_tags(self, *tags):
        """Sets the tags and takes away what the crate carried in their scopes before.

        Returns (added, removed): the tags the crate did not have yet, and the ones
        that had to go. The tags themselves must not share a scope.
        """
        if Tag.clashing(tags):
            raise ValueError('Pro Bereich geht nur ein Tag.')
        present = list(self.tags.all())
        scopes = {tag.scope for tag in tags}
        removed = [tag for tag in present if tag.scope in scopes and tag not in tags]
        added = [tag for tag in tags if tag not in present]
        self.tags.remove(*removed)
        self.tags.add(*added)
        return added, removed

    def get_absolute_url(self):
        return reverse('crates:detail', kwargs={'code': self.code})

    @property
    def has_contents(self):
        return self.items.exists() or self.photos.exists()

    EMPTY_TAG = ('status', 'empty')

    def empty(self):
        """Takes out what the crate holds: items, photos and tags go, status:empty is set.

        Name, description, responsible members and location stay: the box is still
        there. Returns whether anything changed. The photo files stay in place for
        the history, as with a single deleted photo.
        """
        if self.is_dev_null:
            raise ValueError(f'{DEV_NULL_CODE} ist /dev/null und lässt sich nicht leeren.')
        scope, value = self.EMPTY_TAG
        tag = Tag.objects.get_or_create(scope=scope, value=value)[0]
        if not self.has_contents and list(self.tags.all()) == [tag]:
            return False
        with transaction.atomic():
            self.items.all().delete()
            self.photos.all().delete()
            self.tags.set([tag])
            # counts as a change of the crate: "Zuletzt geändert"
            self.save()
        return True

    # What makes up the contents and changes boxes on a move. ID and type
    # belong to the box itself and stay where they are.
    CONTENT_FIELDS = ('name', 'description', 'location', 'needs_attention', 'attention_note', 'attention_reminded_at')

    def swap_contents_with(self, other):
        """Moves the contents into another crate and takes what that one held in return.

        Name, description, responsible members, location, tags, the attention flag
        with its note, items and photos change places. Nothing is lost, and doing
        the same again undoes it. Raises ValueError if the two crates cannot be
        used for a move.
        """
        if other.pk == self.pk:
            raise ValueError('Quelle und Ziel sind dieselbe Crate.')
        if DEV_NULL_CODE in (self.code, other.code):
            raise ValueError(f'{DEV_NULL_CODE} ist /dev/null und nimmt an keinem Umzug teil.')
        with transaction.atomic():
            held = {
                crate.pk: (
                    list(crate.items.values_list('pk', flat=True)), list(crate.photos.values_list('pk', flat=True)),
                    list(crate.responsible.all()), list(crate.tags.all()),
                )
                for crate in (self, other)
            }
            for field in self.CONTENT_FIELDS:
                mine, theirs = getattr(self, field), getattr(other, field)
                setattr(self, field, theirs)
                setattr(other, field, mine)
            for crate, source in ((self, other), (other, self)):
                items, photos, responsible, tags = held[source.pk]
                crate.save()
                # The photo files stay in the folder of the crate they were taken for:
                # older states in the history refer to them by that path.
                Item.objects.filter(pk__in=items).update(crate=crate)
                Photo.objects.filter(pk__in=photos).update(crate=crate)
                crate.responsible.set(responsible)
                crate.tags.set(tags)


class CrateTemplate(models.Model):
    """What a new crate starts with, e.g. "leer": an empty box that belongs to "unbecannt".

    Managers keep the templates under "vorlagen". A template only fills in the
    form for a new crate (see CrateCreateView); crates made from it keep no link
    to it, so changing or deleting a template changes no crate. Its items
    (TemplateItem) become the first contents of such a crate.
    """

    label = models.CharField('Name der Vorlage', max_length=100, unique=True)
    name = models.CharField('Bezeichnung', max_length=200, help_text='So heißen die Crates, die aus der Vorlage entstehen.')
    description = models.TextField('Beschreibung', blank=True)
    crate_type = models.ForeignKey(CrateType, verbose_name='Typ', null=True, on_delete=models.PROTECT, related_name='+')
    responsible = models.ManyToManyField(settings.AUTH_USER_MODEL, verbose_name='Verantwortliche', related_name='+')
    location = models.ForeignKey(
        Location, verbose_name='Lagerort', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )
    tags = models.ManyToManyField(Tag, verbose_name='Tags', blank=True, related_name='+')

    class Meta:
        verbose_name = 'Vorlage'
        verbose_name_plural = 'Vorlagen'
        ordering = ['label']

    def __str__(self):
        return self.label


class TemplateItem(models.Model):
    """An item a crate made from the template starts with; same fields as Item."""

    template = models.ForeignKey(CrateTemplate, verbose_name='Vorlage', on_delete=models.CASCADE, related_name='items')
    name = models.CharField('Bezeichnung', max_length=200)
    quantity = models.PositiveIntegerField('Menge', default=1)
    note = models.CharField('Notiz', max_length=255, blank=True)

    class Meta:
        verbose_name = 'Inhaltsposition der Vorlage'
        verbose_name_plural = 'Inhalt der Vorlage'
        ordering = ['name']

    def __str__(self):
        return f'{self.quantity} × {self.name}'


class Item(models.Model):
    crate = models.ForeignKey(Crate, verbose_name='Cargo Crate', on_delete=models.CASCADE, related_name='items')
    name = models.CharField('Bezeichnung', max_length=200)
    quantity = models.PositiveIntegerField('Menge', default=1)
    note = models.CharField('Notiz', max_length=255, blank=True)

    class Meta:
        verbose_name = 'Inhaltsposition'
        verbose_name_plural = 'Inhalt'
        ordering = ['name']

    def __str__(self):
        return f'{self.quantity} × {self.name}'


def _photo_path(instance, filename):
    # The file name is random; the name from the phone is not kept.
    return f'crates/{instance.crate.code}/{filename}'


class Photo(models.Model):
    """A photo of the contents. The files live under MEDIA_ROOT and are only served to logged-in members."""

    crate = models.ForeignKey(Crate, verbose_name='Cargo Crate', on_delete=models.CASCADE, related_name='photos')
    image = models.FileField('Bild', upload_to=_photo_path)
    thumbnail = models.FileField('Vorschau', upload_to=_photo_path)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name='Hochgeladen von', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='+',
    )
    created_at = models.DateTimeField('Hochgeladen', auto_now_add=True)

    class Meta:
        verbose_name = 'Foto'
        verbose_name_plural = 'Fotos'
        ordering = ['-created_at', '-pk']

    def __str__(self):
        return f'Foto {self.pk} von {self.crate.code}'

    @classmethod
    def create_from_upload(cls, crate, upload, member=None):
        """Scales down the upload and stores image and thumbnail. Raises PhotoError for unusable files."""
        from .photos import process_upload

        image, thumbnail = process_upload(upload)
        name = uuid.uuid4().hex
        photo = cls(crate=crate, uploaded_by=member)
        photo.image.save(f'{name}.jpg', ContentFile(image), save=False)
        photo.thumbnail.save(f'{name}-klein.jpg', ContentFile(thumbnail), save=False)
        photo.save()
        return photo


# Deleting a photo only removes its entry. The files stay as long as an older
# state in the history still shows them; "purge_photo_files" clears the rest.

# The history records a crate together with its items and photos (see history.py).
reversion.register(Crate, follow=('items', 'photos'))
reversion.register(Item)
reversion.register(Photo)
