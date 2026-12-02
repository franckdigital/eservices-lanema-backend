from celery import shared_task

from . import services


@shared_task(name="dfir_partenariats.alerter_echeances")
def alerter_echeances():
    """Tâche quotidienne : constate les conventions expirées et alerte le directeur de la DFIR (préavis, échéances, engagements)."""
    from django.utils import timezone

    from dfir_socle.services import titulaires_fonction
    from workflow.engine import notifier

    expirees = services.constater_expirations()
    jour = timezone.localdate()
    from .models import ConventionPartenariat

    n = 0
    for a in services.alertes(jour):
        if a["niveau"] not in ("critique", "avertissement"):
            continue
        c = ConventionPartenariat.objects.get(pk=a["convention"])
        if c.alerte_envoyee_le and (jour - c.alerte_envoyee_le).days < 7:  # au plus une relance par semaine
            continue
        for u in titulaires_fonction("DFIR_DIRECTEUR")():
            notifier(u, "Convention de partenariat", f"{a['numero']} ({a['partenaire']}) : {a['message']}", lien="/dfir/partenariats")
            n += 1
        ConventionPartenariat.objects.filter(pk=c.pk).update(alerte_envoyee_le=jour)
    return {"expirees": expirees, "notifications": n}
