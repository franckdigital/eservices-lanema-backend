from django.db import migrations

# La facturation du laboratoire relève de l'espace finance : le rôle COMPTABLE administre aussi les proformas et les bons de commande.
CODES = ["admin.proformas", "admin.bons_commande"]


def seed(apps, schema_editor):
    P = apps.get_model("clients", "LaboRolePermission")
    P.objects.bulk_create([P(role="COMPTABLE", permission_code=c, is_granted=True) for c in CODES], ignore_conflicts=True)


def unseed(apps, schema_editor):
    P = apps.get_model("clients", "LaboRolePermission")
    P.objects.filter(role="COMPTABLE", permission_code__in=CODES).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("clients", "0011_seed_referentiels_permissions"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
