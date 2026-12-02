from celery import shared_task

from . import services


@shared_task(name="assets.notifier_alertes")
def notifier_alertes():
    """Tâche quotidienne : garanties expirées et maintenances en retard signalées à la DAAF et au Service financier."""
    from django.contrib.auth.models import User

    from workflow.engine import notifier

    critiques = [a for a in services.alertes() if a["niveau"] == "critique"]
    if not critiques:
        return 0
    noms = ["Direction Administrative et Financière - DAAF", "DAAF — Service financier"]
    for u in User.objects.filter(is_active=True, profile__direction__nom__in=noms, profile__role__in=("DIRECTEUR", "SOUS_DIRECTEUR", "CHEF_SERVICE")):
        notifier(u, "Alertes patrimoine", f"{len(critiques)} alerte(s) critique(s) : {critiques[0]['titre']}", lien="/daaf/patrimoine#alertes")
    return len(critiques)
