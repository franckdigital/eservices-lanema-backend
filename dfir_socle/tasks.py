from celery import shared_task

from . import services


@shared_task(name="dfir_socle.relancer_retards")
def relancer_retards():
    """Tâche quotidienne : rappelle aux validateurs les demandes DFIR dont l'étape dépasse son délai de traitement."""
    from workflow import engine
    from workflow.models import InstanceValidation

    n = 0
    qs = InstanceValidation.objects.filter(statut="EN_COURS", circuit__code__startswith="DFIR_")
    for inst, etape, jours in engine.en_retard(qs):
        for u in engine.titulaires(etape.approbateur, inst.demandeur, etape.fonction):
            engine.notifier(u, "Validation DFIR en retard", f"{inst.circuit.libelle} - {inst.objet_ref or inst.libelle} : {jours} jour(s) de retard sur l'étape « {etape.libelle} »")
            n += 1
    return n
