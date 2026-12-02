from celery import shared_task

from . import services


@shared_task(name="dfir_recherche.relancer_etapes")
def relancer_etapes():
    """Tâche quotidienne : prévient le responsable scientifique des étapes et jalons dépassés (non soumis)."""
    from django.utils import timezone

    from workflow.engine import notifier

    n, jour = 0, timezone.localdate()
    for e in services.retards():
        r = e.projet.responsable
        if r and r.user_id:
            notifier(r.user, "Étape de projet en retard", f"{e.projet.reference} - {e.intitule} : échéance du {e.date_fin_prevue:%d/%m/%Y} dépassée de {(jour - e.date_fin_prevue).days} jour(s)",
                     lien="/dfir/recherche-etudes")
            n += 1
    return n
