import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("shipping", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="shipmentpackage",
            name="package",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="shipment_memberships",
                to="fulfillment.package",
            ),
        ),
        migrations.AlterField(
            model_name="shipmentline",
            name="package_item",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="shipment_lines",
                to="fulfillment.packageitem",
            ),
        ),
        migrations.AddConstraint(
            model_name="shipmentpackage",
            constraint=models.UniqueConstraint(
                fields=("shipment", "package"), name="shipping_shipment_package_uniq"
            ),
        ),
        migrations.AddConstraint(
            model_name="shipmentline",
            constraint=models.UniqueConstraint(
                fields=("shipment", "package_item"), name="shipping_line_ship_item_uniq"
            ),
        ),
    ]
