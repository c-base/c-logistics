from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('crates', '0010_fill_crate_type'),
    ]

    # In reverse the fields come back before 0010 fills them from the type.
    operations = [
        migrations.RemoveField(model_name='crate', name='size'),
        migrations.RemoveField(model_name='crate', name='height_mm'),
        migrations.RemoveField(model_name='crate', name='color'),
    ]
