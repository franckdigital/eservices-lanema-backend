"""Lots A4 et A5 : fiches techniques dynamiques et calculs scientifiques du laboratoire d'analyse.

Un gabarit de fiche (formulaire numérique) remplace un fichier Word/Excel d'un technicien. Il est versionné : une version est
rédigée, vérifiée sur des jeux de test, puis validée par un responsable différent du rédacteur. Une fiche remplie reste
liée pour toujours à la version utilisée (formules comprises).
"""
from django.conf import settings
from django.db import models

from labo_referentiels.models import ModeleFiche

User = settings.AUTH_USER_MODEL


class GabaritFiche(models.Model):
    code = models.CharField(max_length=40, unique=True)
    titre = models.CharField(max_length=255)
    categorie = models.CharField(max_length=15, choices=ModeleFiche.CATEGORIES, default="AUTRE")
    methode = models.ForeignKey("labo_referentiels.MethodeAnalyse", on_delete=models.SET_NULL, null=True, blank=True, related_name="gabarits")
    service = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.SET_NULL, null=True, blank=True, related_name="gabarits_fiches")
    modele_source = models.ForeignKey(ModeleFiche, on_delete=models.SET_NULL, null=True, blank=True, related_name="gabarits", help_text="Fichier Word/Excel dont la fiche est issue")
    description = models.TextField(blank=True)
    actif = models.BooleanField(default=True)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} - {self.titre}"

    def version_validee(self):
        return self.versions.filter(statut="VALIDEE").order_by("-numero").first()


class VersionGabarit(models.Model):
    STATUTS = [("BROUILLON", "Brouillon"), ("EN_VALIDATION", "En validation"), ("VALIDEE", "Validée"), ("OBSOLETE", "Obsolète")]

    gabarit = models.ForeignKey(GabaritFiche, on_delete=models.CASCADE, related_name="versions")
    numero = models.PositiveIntegerField()
    statut = models.CharField(max_length=14, choices=STATUTS, default="BROUILLON")
    structure = models.JSONField(default=dict, blank=True, help_text="Sections, champs, formules et contrôles")
    jeux_test = models.JSONField(default=list, blank=True, help_text="Cas de vérification fournis par le responsable scientifique")
    resultats_tests = models.JSONField(default=dict, blank=True)
    motif = models.CharField(max_length=255, blank=True)
    motif_rejet = models.TextField(blank=True)
    redigee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    validee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    validee_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["gabarit", "-numero"]
        unique_together = ("gabarit", "numero")

    def __str__(self):
        return f"{self.gabarit.code} v{self.numero}"


class FicheSaisie(models.Model):
    STATUTS = [("EN_COURS", "En cours de saisie"), ("SOUMISE", "Soumise"), ("EN_CORRECTION", "Rouverte pour correction"), ("ANNULEE", "Annulée")]
    MODIFIABLES = ("EN_COURS", "EN_CORRECTION")

    numero = models.CharField(max_length=30, unique=True)
    version = models.ForeignKey(VersionGabarit, on_delete=models.PROTECT, related_name="fiches")
    analyse = models.ForeignKey("labo_reception.AnalyseDemandee", on_delete=models.SET_NULL, null=True, blank=True, related_name="fiches")
    echantillon = models.ForeignKey("qualite.Echantillon", on_delete=models.SET_NULL, null=True, blank=True, related_name="fiches_techniques")
    technicien = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="fiches_techniques")
    traitement = models.ForeignKey("FicheTraitement", on_delete=models.SET_NULL, null=True, blank=True, related_name="fiches",
                                   help_text="Fiche de traitement des calculs de l'échantillon (un bloc par paramètre)")
    statut = models.CharField(max_length=14, choices=STATUTS, default="EN_COURS")
    valeurs = models.JSONField(default=dict, blank=True, help_text="Valeurs brutes saisies")
    calculs = models.JSONField(default=dict, blank=True, help_text="Valeurs calculées, avec la formule utilisée")
    anomalies = models.JSONField(default=list, blank=True)
    conformites = models.JSONField(default=dict, blank=True)
    observations = models.TextField(blank=True)
    motif_correction = models.CharField(max_length=255, blank=True)
    resultats = models.ManyToManyField("qualite.ResultatEssai", blank=True, related_name="fiches_techniques")
    soumise_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    soumise_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.numero


class HistoriqueSaisie(models.Model):
    TYPES = [("CREATION", "Création"), ("SAISIE", "Saisie"), ("CORRECTION", "Correction après soumission"), ("SOUMISSION", "Soumission"),
             ("REOUVERTURE", "Réouverture"), ("ANNULATION", "Annulation"), ("PIECE", "Pièce jointe")]

    fiche = models.ForeignKey(FicheSaisie, on_delete=models.CASCADE, related_name="historique")
    type_evenement = models.CharField(max_length=12, choices=TYPES, default="SAISIE")
    champ = models.CharField(max_length=80, blank=True)
    libelle = models.CharField(max_length=255, blank=True)
    ancienne = models.JSONField(null=True, blank=True)
    nouvelle = models.JSONField(null=True, blank=True)
    motif = models.CharField(max_length=255, blank=True)
    auteur = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    date_heure = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_heure", "-id"]


class PieceFiche(models.Model):
    fiche = models.ForeignKey(FicheSaisie, on_delete=models.CASCADE, related_name="pieces")
    champ = models.CharField(max_length=80, blank=True)
    fichier = models.FileField(upload_to="labo/fiches/%Y/")
    nom_original = models.CharField(max_length=255)
    taille = models.PositiveBigIntegerField(default=0)
    legende = models.CharField(max_length=255, blank=True)
    ajoute_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class FicheTraitement(models.Model):
    """Fiche de traitement des calculs d'un échantillon : regroupe un bloc de calcul (fiche technique) par paramètre analysé,
    la fiche de paillasse scannée et les téléchargements (PDF vierge à imprimer, PDF rempli, Excel)."""
    STATUTS = [("EN_COURS", "En cours"), ("SOUMISE", "Tous les paramètres soumis")]

    numero = models.CharField(max_length=30, unique=True)
    echantillon = models.ForeignKey("qualite.Echantillon", on_delete=models.CASCADE, related_name="fiches_traitement")
    fiche_travaux = models.ForeignKey("qualite.FicheExecutionTravaux", on_delete=models.SET_NULL, null=True, blank=True, related_name="fiches_traitement")
    service = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.SET_NULL, null=True, blank=True, related_name="fiches_traitement")
    technicien = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="fiches_traitement")
    statut = models.CharField(max_length=10, choices=STATUTS, default="EN_COURS")
    observations = models.TextField(blank=True)
    # Le technicien vérifie que les informations de la FET (client, échantillon, paramètres) ont été correctement transcrites.
    transcription_verifiee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    transcription_verifiee_le = models.DateTimeField(null=True, blank=True)
    transcription_remarque = models.CharField(max_length=500, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.numero


class PieceTraitement(models.Model):
    TYPES = [("PAILLASSE", "Fiche de paillasse scannée"), ("ENREGISTREMENT", "Enregistrement d'appareil"), ("PHOTO", "Photo"), ("AUTRE", "Autre document")]

    traitement = models.ForeignKey(FicheTraitement, on_delete=models.CASCADE, related_name="pieces")
    type_piece = models.CharField(max_length=15, choices=TYPES, default="PAILLASSE")
    fichier = models.FileField(upload_to="labo/traitements/%Y/")
    nom_original = models.CharField(max_length=255)
    taille = models.PositiveBigIntegerField(default=0)
    legende = models.CharField(max_length=255, blank=True)
    ajoute_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
