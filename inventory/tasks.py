from celery import shared_task

from . import services


@shared_task(name="inventory.notifier_alertes")
def notifier_alertes():
    """Tâche quotidienne : ruptures et lots périmés signalés aux gestionnaires de magasin et au pôle financier."""
    from django.contrib.auth.models import User

    from workflow.engine import notifier

    critiques = [a for a in services.alertes() if a["niveau"] == "critique"]
    if not critiques:
        return 0
    noms = ["Direction Administrative et Financière - DAAF", "DAAF — Service financier"]
    destinataires = set(User.objects.filter(is_active=True, profile__direction__nom__in=noms, profile__role__in=("DIRECTEUR", "SOUS_DIRECTEUR", "CHEF_SERVICE")))
    from .models import Magasin

    for m in Magasin.objects.filter(actif=True).select_related("responsable"):
        if m.responsable and m.responsable.is_active:
            destinataires.add(m.responsable)
    for u in destinataires:
        notifier(u, "Alertes de stock", f"{len(critiques)} alerte(s) critique(s) : {critiques[0]['titre']}", lien="/daaf/stocks#alertes")
    return len(critiques)
