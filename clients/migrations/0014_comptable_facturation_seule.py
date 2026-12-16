from django.db import migrations

# Role « Facturation » (COMPTABLE) : limite aux ecrans de facturation. Il ne voit plus le tableau de bord du laboratoire,
# les clients ni le reporting (droits reattribuables depuis Parametres > Droits & Permissions > Facturation).
RETIRES = ["dashboard.view", "clients.view", "reporting.view"]
ACCORDES = ["facturation.view", "facturation.manage", "facturation.valider_paiement", "facturation.encaisser",
            "admin.proformas", "admin.bons_commande", "notifications.view"]


def appliquer(apps, schema_editor):
    P = apps.get_model("clients", "LaboRolePermission")
    for code in RETIRES:
        P.objects.update_or_create(role="COMPTABLE", permission_code=code, defaults={"is_granted": False})
    for code in ACCORDES:
        P.objects.get_or_create(role="COMPTABLE", permission_code=code, defaults={"is_granted": True})


def annuler(apps, schema_editor):
    P = apps.get_model("clients", "LaboRolePermission")
    P.objects.filter(role="COMPTABLE", permission_code__in=RETIRES).update(is_granted=True)


class Migration(migrations.Migration):

    dependencies = [
        ("clients", "0013_roles_circuit_resultats"),
    ]

    operations = [
        migrations.RunPython(appliquer, annuler),
    ]
