import hashlib
import secrets

from django.conf import settings
from django.db import models

SCOPES = [("indicateurs", "Indicateurs de pilotage"), ("sessions", "Sessions de formation"), ("missions", "Missions d'assistance technique"),
          ("intervenants", "Formateurs et experts (heures réalisées)")]


class ObjectifAnnuel(models.Model):
    """Objectif annuel de la DFIR sur un indicateur du catalogue (suivi prévu / réalisé calculé à partir des données des lots 2 à 11)."""

    annee = models.PositiveIntegerField()
    indicateur = models.CharField(max_length=80, help_text="Code d'un indicateur du catalogue")
    cible = models.DecimalField(max_digits=16, decimal_places=2)
    commentaire = models.CharField(max_length=255, blank=True)
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["annee", "indicateur"]
        unique_together = [("annee", "indicateur")]


class CleApiExterne(models.Model):
    """Clé d'accès, en lecture seule, d'un système externe (RH, laboratoire...) à l'API de la DFIR. Seule l'empreinte de la clé est conservée."""

    nom = models.CharField(max_length=120)
    prefixe = models.CharField(max_length=12, unique=True)
    empreinte = models.CharField(max_length=64, unique=True)
    scopes = models.JSONField(default=list)
    actif = models.BooleanField(default=True)
    expire_le = models.DateField(null=True, blank=True)
    derniere_utilisation = models.DateTimeField(null=True, blank=True)
    nombre_appels = models.PositiveIntegerField(default=0)
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @staticmethod
    def empreinte_de(cle):
        return hashlib.sha256(cle.encode()).hexdigest()

    @classmethod
    def generer(cls, nom, scopes, user=None, expire_le=None):
        """Crée une clé ; retourne (objet, clé en clair). La clé en clair n'est jamais conservée."""
        cle = "dfir_" + secrets.token_urlsafe(32)
        obj = cls.objects.create(nom=nom, prefixe=cle[:12], empreinte=cls.empreinte_de(cle), scopes=list(scopes), cree_par=user, expire_le=expire_le)
        return obj, cle
