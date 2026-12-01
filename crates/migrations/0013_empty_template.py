from django.db import migrations


def create_empty_template(apps, schema_editor):
    """The first template: "leer", an empty box of no particular type that belongs to "unbecannt"."""
    CrateTemplate = apps.get_model('crates', 'CrateTemplate')
    CrateType = apps.get_model('crates', 'CrateType')
    Member = apps.get_model('members', 'Member')
    custom, _ = CrateType.objects.get_or_create(name='CUSTOM', length_mm=None, width_mm=None, height_mm=None, color='')
    template, created = CrateTemplate.objects.get_or_create(label='leer', defaults={'name': 'leer', 'crate_type': custom})
    unknown = Member.objects.filter(username='unbecannt').first()
    if created and unknown is not None:
        template.responsible.add(unknown)


class Migration(migrations.Migration):

    dependencies = [
        ('crates', '0012_crate_template'),
        ('members', '0003_unknown_member'),
    ]

    operations = [
        # Going back leaves the template alone: the table goes with 0012 anyway.
        migrations.RunPython(create_empty_template, migrations.RunPython.noop),
    ]
