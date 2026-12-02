from celery import shared_task

from . import services


@shared_task(name="treasury.notifier_alertes")
def notifier_alertes():
    """Tâche quotidienne : prévient la DAAF, le Service financier et l'Agent comptable des alertes critiques de trésorerie."""
    from django.contrib.auth.models import User

    from workflow.engine import notifier

    critiques = [a for a in services.alertes() if a["niveau"] == "critique"]
    if not critiques:
        return 0
    noms = ["Direction Administrative et Financière - DAAF", "DAAF — Service financier", "Agence comptable"]
    for u in User.objects.filter(is_active=True, profile__direction__nom__in=noms, profile__role__in=("DIRECTEUR", "SOUS_DIRECTEUR", "CHEF_SERVICE")):
        notifier(u, "Alertes de trésorerie", f"{len(critiques)} alerte(s) critique(s) : {critiques[0]['titre']}", lien="/daaf/tresorerie#dashboard")
    return len(critiques)
