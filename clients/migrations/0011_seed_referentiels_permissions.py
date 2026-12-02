from django.db import migrations

# Droits par défaut du lot A1 (référentiels et méthodes d'analyse) : modifiables ensuite dans Administration > Permissions.
DROITS = {
    "GESTIONNAIRE": ["referentiels.view", "referentiels.manage", "referentiels.valider"],
    "TECHNICIEN": ["referentiels.view"],
    "RECEPTION": ["referentiels.view"],
}


def seed(apps, schema_editor):
    P = apps.get_model("clients", "LaboRolePermission")
    P.objects.bulk_create([P(role=r, permission_code=c, is_granted=True) for r, codes in DROITS.items() for c in codes], ignore_conflicts=True)


def unseed(apps, schema_editor):
    P = apps.get_model("clients", "LaboRolePermission")
    P.objects.filter(permission_code__startswith="referentiels.").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("clients", "0010_seed_reception_role_permissions"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
