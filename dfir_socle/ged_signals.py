"""Dépôt automatique dans la GED des livrables produits par les modules de la DFIR (aucune ressaisie, aucun second stockage à gérer à la main).
Ne bloque jamais l'enregistrement du module d'origine : en cas d'échec le livrable reste disponible là où il a été déposé."""
import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

from . import ged

log = logging.getLogger(__name__)


def _deposer(*args, **kwargs):
    try:
        ged.deposer(*args, **kwargs)
    except Exception:  # noqa: BLE001
        log.exception("Dépôt GED de la DFIR impossible")


@receiver(post_save, sender="dfir_recherche.VersionRapport")
def _version_de_rapport(sender, instance, created, **kwargs):
    if created and instance.fichier:
        r = instance.rapport
        _deposer(instance.fichier, titre=f"Rapport : {r.titre}", chemin_categorie=["Recherche et études", "Rapports de recherche"], code_dossier="projet_recherche",
                 dossier=r.projet, auteur=instance.depose_par, commentaire=instance.commentaire or f"Version {instance.numero}")


@receiver(post_save, sender="dfir_partenariats.ConventionPartenariat")
def _convention(sender, instance, **kwargs):
    if instance.document:
        _deposer(instance.document, titre=f"Convention {instance.numero} : {instance.objet}", chemin_categorie=["Partenariats", "Conventions"], code_dossier="convention",
                 dossier=instance, auteur=None)


@receiver(post_save, sender="dfir_assistance.MissionAssistance")
def _rapport_de_mission(sender, instance, **kwargs):
    if instance.rapport_final:
        _deposer(instance.rapport_final, titre=f"Rapport de mission {instance.reference}", chemin_categorie=["Assistance technique", "Rapports de mission"], code_dossier="mission",
                 dossier=instance, auteur=instance.cree_par)
