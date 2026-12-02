from celery import shared_task


@shared_task(name="labo_reception.alerter_retards")
def alerter_retards():
    """Tâche quotidienne : alerte les techniciens et les responsables sur les analyses en retard ou à rendre demain (une alerte par analyse et par jour)."""
    from . import services

    return services.alerter_retards()
