from celery import shared_task


@shared_task(name="labo_qualite.alerter_peremptions")
def alerter_peremptions():
    """Tâche quotidienne : alertes de péremption des lots de réactifs et rappel des étalonnages échus."""
    from . import moyens

    return moyens.alerter_peremptions()
