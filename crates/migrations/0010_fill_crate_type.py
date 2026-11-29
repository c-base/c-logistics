from django.db import migrations

# The types c-base has: Euroboxes, all of them grey.
STANDARD = [(600, 400, 170), (600, 400, 320), (640, 400, 420)]
DEFAULT_COLOR = 'grau'


def fill_types(apps, schema_editor):
    """Turns base size, height and colour of every crate into a type.

    A crate with a base size and a height becomes a EUROBOX of these dimensions;
    without a colour it counts as grey, like all boxes so far. Everything else –
    no height, base size "Sonstiges" – becomes CUSTOM. What a crate held in
    these fields beyond that is not carried over.
    """
    CrateType = apps.get_model('crates', 'CrateType')
    Crate = apps.get_model('crates', 'Crate')
    custom, _ = CrateType.objects.get_or_create(name='CUSTOM', length_mm=None, width_mm=None, height_mm=None, color='')
    for length, width, height in STANDARD:
        CrateType.objects.get_or_create(name='EUROBOX', length_mm=length, width_mm=width, height_mm=height, color=DEFAULT_COLOR)
    for crate in Crate.objects.all():
        crate_type = custom
        length, _, width = crate.size.partition('x')
        if crate.height_mm == 420 and crate.size in ('600x400', 'other'):
            # the 420 mm boxes are 640 long, a base size the old selection did not offer
            length, width = '640', '400'
        if length.isdecimal() and width.isdecimal() and crate.height_mm:
            crate_type, _ = CrateType.objects.get_or_create(
                name='EUROBOX', length_mm=int(length), width_mm=int(width), height_mm=crate.height_mm,
                color=' '.join(crate.color.lower().split()) or DEFAULT_COLOR,
            )
        Crate.objects.filter(pk=crate.pk).update(crate_type=crate_type)


def restore_fields(apps, schema_editor):
    Crate = apps.get_model('crates', 'Crate')
    for crate in Crate.objects.select_related('crate_type'):
        kind = crate.crate_type
        size = f'{kind.length_mm}x{kind.width_mm}' if kind and kind.length_mm and kind.width_mm else 'other'
        if size not in ('600x400', '400x300', '300x200'):
            size = 'other'
        Crate.objects.filter(pk=crate.pk).update(
            size=size, height_mm=kind.height_mm if kind else None, color=kind.color if kind else '',
        )


class Migration(migrations.Migration):

    dependencies = [
        ('crates', '0009_crate_type'),
    ]

    operations = [
        migrations.RunPython(fill_types, restore_fields),
    ]
