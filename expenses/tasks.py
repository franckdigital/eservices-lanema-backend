from celery import shared_task

from . import services


@shared_task(name="expenses.generer_depenses_recurrentes")
def generer_depenses_recurrentes():
    """Tâche quotidienne : crée les dossiers (brouillons) des dépenses récurrentes échues."""
    return len(services.generer_recurrentes())
