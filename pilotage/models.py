"""Lot 12 - Pilotage, audit, contrôle interne et reporting (lot transversal).

Les tableaux de bord, indicateurs, tendances, alertes et anomalies sont calculés à partir des lots 1 à 11 (aucune donnée dupliquée).
Ce module stocke ce qui lui est propre : missions d'audit et recommandations, référentiel et exécutions des contrôles internes,
traitement des anomalies détectées et rapports périodiques générés.
"""
from django.contrib.auth.models import User
from django.db import models


class Audit(models.Model):
    TYPES = [("INTERNE", "Audit interne"), ("EXTERNE", "Audit externe"), ("COUR_COMPTES", "Cour des comptes"), ("CONTROLE_ETAT", "Contrôle d'État / tutelle"),
             ("COMMISSAIRE", "Commissariat aux comptes"), ("BAILLEUR", "Audit d'un bailleur")]
    STATUTS = [("PLANIFIE", "Planifié"), ("EN_COURS", "En cours"), ("RAPPORT_PROVISOIRE", "Rapport provisoire"), ("RAPPORT_DEFINITIF", "Rapport définitif"), ("CLOS", "Clos")]

    reference = models.CharField(max_length=40, unique=True, blank=True, null=True)
    titre = models.CharField(max_length=255)
    type_audit = models.CharField(max_length=14, choices=TYPES, default="INTERNE")
    auditeur = models.CharField("Auditeur ou cabinet", max_length=200, blank=True)
    perimetre = models.TextField(blank=True)
    direction = models.ForeignKey("core.Direction", on_delete=models.SET_NULL, null=True, blank=True, related_name="audits")
    date_debut = models.DateField()
    date_fin = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=18, choices=STATUTS, default="PLANIFIE")
    synthese = models.TextField(blank=True)
    rapport = models.FileField(upload_to="audits/%Y/", null=True, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_debut", "-id"]


class Recommandation(models.Model):
    CRITICITES = [("HAUTE", "Haute"), ("MOYENNE", "Moyenne"), ("FAIBLE", "Faible")]
    STATUTS = [("OUVERTE", "Ouverte"), ("EN_COURS", "En cours"), ("MISE_EN_OEUVRE", "Mise en œuvre (à vérifier)"), ("CLOSE", "Close (vérifiée)"), ("NON_RETENUE", "Non retenue")]

    audit = models.ForeignKey(Audit, on_delete=models.CASCADE, null=True, blank=True, related_name="recommandations")
    numero = models.CharField(max_length=40, blank=True)
    libelle = models.TextField()
    processus = models.CharField(max_length=20, blank=True)
    criticite = models.CharField(max_length=8, choices=CRITICITES, default="MOYENNE")
    direction = models.ForeignKey("core.Direction", on_delete=models.SET_NULL, null=True, blank=True, related_name="recommandations")
    responsable = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="recommandations")
    echeance = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=15, choices=STATUTS, default="OUVERTE")
    avancement = models.PositiveSmallIntegerField(default=0)
    motif_non_retenue = models.CharField(max_length=255, blank=True)
    verifiee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    verifiee_le = models.DateField(null=True, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["statut", "echeance", "id"]


class SuiviRecommandation(models.Model):
    recommandation = models.ForeignKey(Recommandation, on_delete=models.CASCADE, related_name="suivis")
    date = models.DateField()
    avancement = models.PositiveSmallIntegerField()
    commentaire = models.TextField()
    preuve = models.FileField(upload_to="audits/preuves/%Y/", null=True, blank=True)
    par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-date", "-id"]


class PointControle(models.Model):
    PROCESSUS = [("BUDGET", "Budget"), ("DEPENSES", "Dépenses"), ("RECETTES", "Recettes"), ("TRESORERIE", "Trésorerie"), ("COMPTABILITE", "Comptabilité"), ("ACHATS", "Achats et marchés"),
                 ("PATRIMOINE", "Patrimoine"), ("STOCKS", "Stocks"), ("PAIE", "Personnel et paie"), ("PROJETS", "Projets"), ("AUTRE", "Autre")]
    FREQUENCES = [("MENSUELLE", "Mensuelle"), ("TRIMESTRIELLE", "Trimestrielle"), ("SEMESTRIELLE", "Semestrielle"), ("ANNUELLE", "Annuelle")]

    code = models.CharField(max_length=20, unique=True)
    libelle = models.CharField(max_length=255)
    processus = models.CharField(max_length=14, choices=PROCESSUS)
    objectif = models.TextField(blank=True)
    frequence = models.CharField(max_length=14, choices=FREQUENCES, default="MENSUELLE")
    direction = models.ForeignKey("core.Direction", on_delete=models.SET_NULL, null=True, blank=True, related_name="points_controle")
    regle_anomalie = models.CharField("Règle de détection associée", max_length=40, blank=True, help_text="Code d'une règle de détection automatique d'anomalies")
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["processus", "code"]


class ExecutionControle(models.Model):
    RESULTATS = [("CONFORME", "Conforme"), ("PARTIEL", "Partiellement conforme"), ("NON_CONFORME", "Non conforme")]

    point = models.ForeignKey(PointControle, on_delete=models.CASCADE, related_name="executions")
    date_controle = models.DateField()
    periode = models.CharField("Période contrôlée", max_length=40)
    resultat = models.CharField(max_length=12, choices=RESULTATS)
    constat = models.TextField(blank=True)
    preuve = models.FileField(upload_to="controles/%Y/", null=True, blank=True)
    recommandation = models.ForeignKey(Recommandation, on_delete=models.SET_NULL, null=True, blank=True, related_name="controles")
    par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-date_controle", "-id"]


class TraitementAnomalie(models.Model):
    """Décision prise sur une anomalie détectée automatiquement (la clé identifie l'anomalie de façon stable)."""

    DECISIONS = [("JUSTIFIEE", "Justifiée"), ("CORRIGEE", "Corrigée"), ("FAUX_POSITIF", "Faux positif")]

    cle = models.CharField(max_length=120, unique=True)
    regle = models.CharField(max_length=40)
    decision = models.CharField(max_length=12, choices=DECISIONS)
    commentaire = models.TextField()
    par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    le = models.DateTimeField(auto_now_add=True)


class RapportPeriodique(models.Model):
    TYPES = [("MENSUEL", "Mensuel"), ("TRIMESTRIEL", "Trimestriel"), ("SEMESTRIEL", "Semestriel"), ("ANNUEL", "Annuel"), ("PERSONNALISE", "Période personnalisée")]

    type_rapport = models.CharField(max_length=12, choices=TYPES)
    titre = models.CharField(max_length=255)
    du = models.DateField()
    au = models.DateField()
    fichier_pdf = models.FileField(upload_to="rapports/%Y/", null=True, blank=True)
    fichier_xlsx = models.FileField(upload_to="rapports/%Y/", null=True, blank=True)
    indicateurs = models.JSONField(default=dict, blank=True)
    genere_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    genere_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-genere_le"]
