"""Dossier client du laboratoire : un dossier par client, ouvert à la première fiche d'exécution des travaux.

Le dossier ne recopie aucun fichier : il indexe les documents déjà produits par la plateforme (devis, bon de commande, facture,
fiche d'exécution, registre, fiches de traitement et scans de paillasse, rapports d'essai et leurs envois), regroupés par affaire
(demande de devis du client)."""
from django.conf import settings
from django.db import models

User = settings.AUTH_USER_MODEL


class DossierClient(models.Model):
    numero = models.CharField(max_length=40, unique=True)
    client = models.OneToOneField(User, on_delete=models.CASCADE, related_name="dossier_labo")
    fet_origine = models.ForeignKey("qualite.FicheExecutionTravaux", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return self.numero
