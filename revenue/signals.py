from django.db.models.signals import post_save
from django.dispatch import receiver

from workflow.engine import validation_terminee
from workflow.models import InstanceValidation

from . import services


@receiver(validation_terminee, sender=InstanceValidation)
def _reagir_a_la_validation(sender, instance, **kwargs):
    if instance.objet_type.startswith("revenue."):
        services.appliquer_decision(instance)


def _brancher_factures():
    """Rattachement automatique des factures du laboratoire à un titre de recette.
    Désactivé par défaut : paramètre « titres_auto_factures » (Administration financière > Paramètres).
    Ne bloque jamais le circuit de facturation du laboratoire."""
    from facturation.models import Facture

    @receiver(post_save, sender=Facture, weak=False, dispatch_uid="revenue_titre_depuis_facture")
    def _facture_enregistree(sender, instance, **kwargs):
        try:
            from referentiels.services import get_parametre

            if get_parametre("titres_auto_factures", False):
                services.titre_depuis_facture(instance)
        except Exception:  # pragma: no cover - jamais d'impact sur la facturation
            pass


_brancher_factures()
