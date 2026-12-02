"""Lots A2 et A3 du laboratoire d'analyse : réception des échantillons (contrôle, refus, pièces, traçabilité) et programmation des analyses.

Les échantillons (qualite.Echantillon), les essais (qualite.Essai) et les demandes d'analyse (facturation) existent déjà : ces modèles les complètent sans les remplacer.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone

User = settings.AUTH_USER_MODEL


class ReceptionEchantillon(models.Model):
    """Fiche de réception d'un échantillon : agent, contrôle de conformité, décision (acceptation, réserves ou refus)."""

    DECISIONS = [("ACCEPTE", "Accepté"), ("SOUS_RESERVE", "Accepté sous réserve"), ("REFUSE", "Refusé")]

    echantillon = models.OneToOneField("qualite.Echantillon", on_delete=models.CASCADE, related_name="reception")
    matrice = models.ForeignKey("labo_referentiels.Matrice", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    receptionnaire = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    date_heure_reception = models.DateTimeField(default=timezone.now)
    conditionnement = models.CharField(max_length=160, blank=True)
    quantite_suffisante = models.BooleanField(null=True, blank=True)
    conditionnement_conforme = models.BooleanField(null=True, blank=True)
    etat_conforme = models.BooleanField(null=True, blank=True)
    delai_conforme = models.BooleanField(null=True, blank=True, help_text="Échantillon arrivé dans un délai compatible avec l'analyse")
    decision = models.CharField(max_length=12, choices=DECISIONS, default="ACCEPTE")
    observations = models.TextField(blank=True, help_text="Réserves ou observations du contrôle")
    motif_refus = models.TextField(blank=True)
    refuse_le = models.DateTimeField(null=True, blank=True)
    refuse_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    client_informe_le = models.DateTimeField(null=True, blank=True)
    client_informe_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    CONTROLES = ("quantite_suffisante", "conditionnement_conforme", "etat_conforme", "delai_conforme")

    @property
    def non_conformites(self):
        return [c for c in self.CONTROLES if getattr(self, c) is False]


class PieceEchantillon(models.Model):
    TYPES = [("PHOTO", "Photographie"), ("BON_PRELEVEMENT", "Bon de prélèvement"), ("COURRIER", "Courrier du client"), ("AUTRE", "Autre pièce")]

    echantillon = models.ForeignKey("qualite.Echantillon", on_delete=models.CASCADE, related_name="pieces")
    type_piece = models.CharField(max_length=16, choices=TYPES, default="PHOTO")
    fichier = models.FileField(upload_to="labo/echantillons/%Y/")
    nom_original = models.CharField(max_length=255, blank=True)
    taille = models.PositiveBigIntegerField(default=0)
    legende = models.CharField(max_length=255, blank=True)
    ajoute_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class MouvementEchantillon(models.Model):
    """Journal de la vie physique d'un échantillon : réception, stockage, transferts entre services, sorties. Jamais modifié ni supprimé."""

    TYPES = [("RECEPTION", "Réception"), ("STOCKAGE", "Mise en stockage"), ("TRANSFERT", "Transfert"), ("ANALYSE", "Sortie pour analyse"), ("RETOUR", "Retour en stockage"),
             ("RESTITUTION", "Restitution au client"), ("ELIMINATION", "Élimination"), ("REFUS", "Refus")]

    echantillon = models.ForeignKey("qualite.Echantillon", on_delete=models.CASCADE, related_name="mouvements")
    type_mouvement = models.CharField(max_length=12, choices=TYPES)
    date_heure = models.DateTimeField(default=timezone.now)
    de_emplacement = models.CharField(max_length=255, blank=True)
    vers_emplacement = models.CharField(max_length=255, blank=True)
    service = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", help_text="Service destinataire")
    agent = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    commentaire = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["date_heure", "id"]


class AnalyseDemandee(models.Model):
    """Une analyse à réaliser sur un échantillon : choisie dans le catalogue (méthode ou paramètre), affectée à un service et à un technicien, programmée avec un délai."""

    PRIORITES = [("NORMALE", "Normale"), ("URGENTE", "Urgente")]
    STATUTS = [("A_PROGRAMMER", "À programmer"), ("PROGRAMMEE", "Programmée"), ("EN_COURS", "En cours"), ("SUSPENDUE", "Suspendue"), ("TERMINEE", "Terminée"), ("ANNULEE", "Annulée")]
    OUVERTES = ("A_PROGRAMMER", "PROGRAMMEE", "EN_COURS", "SUSPENDUE")

    echantillon = models.ForeignKey("qualite.Echantillon", on_delete=models.CASCADE, related_name="analyses")
    methode = models.ForeignKey("labo_referentiels.MethodeAnalyse", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    parametre = models.ForeignKey("labo_referentiels.ParametreAnalytique", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    libelle = models.CharField(max_length=255)
    service = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.SET_NULL, null=True, blank=True, related_name="analyses_demandees")
    technicien = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="analyses_affectees")
    priorite = models.CharField(max_length=8, choices=PRIORITES, default="NORMALE")
    statut = models.CharField(max_length=13, choices=STATUTS, default="A_PROGRAMMER")
    date_prevue = models.DateField(null=True, blank=True, help_text="Jour où l'analyse est programmée")
    date_limite = models.DateField(null=True, blank=True, help_text="Délai à respecter")
    date_debut = models.DateField(null=True, blank=True)
    date_fin = models.DateField(null=True, blank=True)
    motif_suspension = models.CharField(max_length=255, blank=True)
    suspendue_le = models.DateField(null=True, blank=True)
    complementaire = models.BooleanField(default=False, help_text="Analyse demandée en cours de travail, en complément")
    origine = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="complements")
    motif_complement = models.CharField(max_length=255, blank=True)
    essai = models.OneToOneField("qualite.Essai", on_delete=models.SET_NULL, null=True, blank=True, related_name="analyse_demandee")
    derniere_alerte = models.DateField(null=True, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date_limite", "-priorite", "id"]

    @property
    def en_retard(self):
        return bool(self.date_limite and self.statut in self.OUVERTES and self.date_limite < timezone.localdate())
