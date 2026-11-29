import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('crates', '0008_tags'),
    ]

    operations = [
        migrations.CreateModel(
            name='CrateType',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(help_text='z. B. EUROBOX oder POSTBOX', max_length=50, verbose_name='Bezeichnung')),
                ('length_mm', models.PositiveIntegerField(blank=True, null=True, verbose_name='Länge (mm)')),
                ('width_mm', models.PositiveIntegerField(blank=True, null=True, verbose_name='Breite (mm)')),
                ('height_mm', models.PositiveIntegerField(blank=True, null=True, verbose_name='Höhe (mm)')),
                ('color', models.CharField(blank=True, max_length=50, verbose_name='Farbe')),
            ],
            options={
                'verbose_name': 'Typ',
                'verbose_name_plural': 'Typen',
                'ordering': ['name', 'length_mm', 'width_mm', 'height_mm', 'color'],
                'constraints': [models.UniqueConstraint(
                    fields=('name', 'length_mm', 'width_mm', 'height_mm', 'color'),
                    name='unique_crate_type',
                )],
            },
        ),
        migrations.AddField(
            model_name='crate',
            name='crate_type',
            field=models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.PROTECT, related_name='crates',
                to='crates.cratetype', verbose_name='Typ',
            ),
        ),
    ]
