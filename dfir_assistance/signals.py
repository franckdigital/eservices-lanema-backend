from django.dispatch import receiver

from workflow.engine import validation_terminee
from workflow.models import InstanceValidation

from . import services


@receiver(validation_terminee, sender=InstanceValidation)
def _reagir_a_la_validation(sender, instance, **kwargs):
    if instance.objet_type.startswith("dfir_assistance."):
        services.appliquer_decision(instance)
