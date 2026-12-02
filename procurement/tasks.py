from celery import shared_task

from . import services


@shared_task(name="procurement.notifier_alertes")
def notifier_alertes():
    """Tâche quotidienne : prévient la DAAF et le Service financier des alertes critiques sur les marchés (garanties échues, retards, documents expirés)."""
    from django.contrib.auth.models import User

    from workflow.engine import notifier

    critiques = [a for a in services.alertes() if a["niveau"] == "critique"]
    if not critiques:
        return 0
    noms = ["Direction Administrative et Financière - DAAF", "DAAF — Service financier"]
    for u in User.objects.filter(is_active=True, profile__direction__nom__in=noms, profile__role__in=("DIRECTEUR", "SOUS_DIRECTEUR", "CHEF_SERVICE")):
        notifier(u, "Alertes marchés publics", f"{len(critiques)} alerte(s) critique(s) : {critiques[0]['titre']}", lien="/daaf/marches#alertes")
    return len(critiques)
