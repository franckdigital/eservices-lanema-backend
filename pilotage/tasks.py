from celery import shared_task

from . import services


@shared_task(name="pilotage.notifier_alertes")
def notifier_alertes():
    """Tâche quotidienne : synthèse des alertes critiques consolidées et des anomalies, envoyée à la DG et à la DAAF."""
    from django.contrib.auth.models import User
    from django.db.models import Q

    from workflow.engine import notifier

    critiques = [a for a in services.alertes_consolidees() if a["niveau"] == "critique"]
    if not critiques:
        return 0
    modules = sorted({a["module"] for a in critiques})
    dest = User.objects.filter(is_active=True).filter(Q(profile__role="ADMIN") | Q(profile__direction__type_direction="direction_generale", profile__role="DIRECTEUR")
                                                    | Q(profile__direction__nom="Direction Administrative et Financière - DAAF", profile__role__in=("DIRECTEUR", "SOUS_DIRECTEUR")))
    for u in dest.distinct():
        notifier(u, "Synthèse des alertes financières", f"{len(critiques)} alerte(s) critique(s) : {', '.join(modules)}", lien="/directions-360/pilotage#alertes")
    return len(critiques)
