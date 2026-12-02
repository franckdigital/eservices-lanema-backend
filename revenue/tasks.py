from celery import shared_task

from . import services


@shared_task(name="revenue.notifier_relances")
def notifier_relances():
    """Tâche quotidienne : prévient le Service financier des titres à relancer (aucun message n'est envoyé aux clients)."""
    from django.contrib.auth.models import User

    from workflow.engine import notifier

    a_faire = services.relances_a_faire()
    if not a_faire:
        return 0
    destinataires = [u for u in User.objects.filter(is_active=True, profile__direction__nom="DAAF — Service financier", profile__role__in=("DIRECTEUR", "SOUS_DIRECTEUR", "CHEF_SERVICE"))]
    for u in destinataires:
        notifier(u, "Relances à effectuer", f"{len(a_faire)} titre(s) de recette échu(s) nécessitent une relance.", lien="/daaf/recettes#creances")
    return len(a_faire)
