"""Lot 10 - Gestion financière des ressources humaines et de la paie.

Le calcul de la paie reste dans le logiciel RH/paie : ce module en importe les résultats mensuels (par agent et par rubrique), les valide,
les impute au budget (lignes de personnel, comptes 66) et en tire les états : effectifs budgétaires, masse salariale, charges par direction,
indemnités, primes, heures supplémentaires, charges sociales, avances au personnel, missions, prévisions et simulations.
Les montants individuels sont des données personnelles : leur consultation est réservée à l'encadrement du pôle financier et journalisée.
"""
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models

D0 = Decimal("0")


class RubriquePaie(models.Model):
    NATURES = [
        ("SALAIRE_BASE", "Salaire de base"), ("INDEMNITE", "Indemnité"), ("PRIME", "Prime"), ("HEURES_SUP", "Heures supplémentaires"),
        ("AVANTAGE", "Avantage en nature"), ("CHARGE_PATRONALE", "Charge sociale patronale"), ("RETENUE", "Retenue salariale"),
        ("RETENUE_AVANCE", "Remboursement d'avance"), ("AUTRE", "Autre"),
    ]
    BRUT = ("SALAIRE_BASE", "INDEMNITE", "PRIME", "HEURES_SUP", "AVANTAGE")

    code = models.CharField(max_length=20, unique=True, help_text="Code de la rubrique dans le logiciel de paie")
    libelle = models.CharField(max_length=150)
    nature = models.CharField(max_length=18, choices=NATURES)
    compte = models.ForeignKey("comptabilite_ecritures.CompteComptable", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["nature", "code"]

    @property
    def cout_employeur(self):
        """Entre dans la masse salariale (coût pour le LANEMA) : brut + charges patronales."""
        return self.nature in self.BRUT or self.nature == "CHARGE_PATRONALE"


class AgentPaie(models.Model):
    STATUT_CHOICES = [("ACTIF", "Actif"), ("SORTI", "Sorti")]

    matricule = models.CharField(max_length=50, unique=True)
    nom = models.CharField(max_length=200)
    fiche = models.OneToOneField("core.FicheAgent", on_delete=models.SET_NULL, null=True, blank=True, related_name="dossier_paie")
    direction = models.ForeignKey("core.Direction", on_delete=models.SET_NULL, null=True, blank=True, related_name="agents_paie")
    emploi = models.CharField(max_length=200, blank=True)
    categorie = models.CharField("Catégorie / grade", max_length=100, blank=True)
    statut = models.CharField(max_length=6, choices=STATUT_CHOICES, default="ACTIF")
    date_entree = models.DateField(null=True, blank=True)
    date_sortie = models.DateField(null=True, blank=True)
    salaire_base = models.DecimalField("Salaire de base mensuel", max_digits=14, decimal_places=2, default=D0)

    class Meta:
        ordering = ["nom"]

    def __str__(self):  # pragma: no cover
        return f"{self.matricule} {self.nom}"


class EffectifBudgetaire(models.Model):
    """Postes budgétés par direction et par emploi pour l'exercice."""

    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="effectifs_budgetaires")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="effectifs_budgetaires")
    emploi = models.CharField(max_length=200)
    categorie = models.CharField(max_length=100, blank=True)
    effectif = models.PositiveIntegerField()
    cout_mensuel_moyen = models.DecimalField("Coût employeur mensuel moyen", max_digits=14, decimal_places=2, default=D0)

    class Meta:
        ordering = ["direction__nom", "emploi"]
        constraints = [models.UniqueConstraint(fields=["exercice", "direction", "emploi"], name="uniq_effectif_budgetaire")]


class PeriodePaie(models.Model):
    STATUT_CHOICES = [("IMPORTEE", "Importée"), ("VALIDEE", "Validée"), ("IMPUTEE", "Imputée au budget")]

    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="periodes_paie")
    mois = models.PositiveSmallIntegerField()
    statut = models.CharField(max_length=8, choices=STATUT_CHOICES, default="IMPORTEE")
    fichier = models.FileField(upload_to="paie/%Y/", null=True, blank=True)
    importee_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    importee_le = models.DateTimeField(auto_now_add=True)
    rapport_import = models.JSONField(default=dict, blank=True)
    validee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    validee_le = models.DateTimeField(null=True, blank=True)
    imputation = models.JSONField(default=dict, blank=True, help_text="Mouvements budgétaires créés et montants non imputés")

    class Meta:
        ordering = ["-exercice__date_debut", "-mois"]
        constraints = [models.UniqueConstraint(fields=["exercice", "mois"], name="uniq_periode_paie")]

    @property
    def code(self):
        return f"{self.exercice.date_debut.year}-{self.mois:02d}"


class LignePaie(models.Model):
    periode = models.ForeignKey(PeriodePaie, on_delete=models.CASCADE, related_name="lignes")
    agent = models.ForeignKey(AgentPaie, on_delete=models.PROTECT, related_name="lignes_paie")
    rubrique = models.ForeignKey(RubriquePaie, on_delete=models.PROTECT, related_name="lignes")
    direction = models.ForeignKey("core.Direction", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", help_text="Direction de l'agent au moment de la paie")
    montant = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["periode", "agent", "rubrique"], name="uniq_ligne_paie")]


class AvancePersonnel(models.Model):
    STATUT_CHOICES = [("DEMANDEE", "En validation"), ("AUTORISEE", "Autorisée"), ("REJETEE", "Rejetée"), ("SOLDEE", "Soldée")]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    agent = models.ForeignKey(AgentPaie, on_delete=models.PROTECT, related_name="avances")
    montant = models.DecimalField(max_digits=14, decimal_places=2)
    motif = models.CharField(max_length=255)
    nombre_echeances = models.PositiveSmallIntegerField(default=1)
    date_demande = models.DateField()
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="DEMANDEE")
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    autorisee_le = models.DateField(null=True, blank=True)
    saisie_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-date_demande", "-id"]


class SimulationMasse(models.Model):
    """Scénario de masse salariale annuelle (prévision ou simulation)."""

    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="simulations_masse")
    libelle = models.CharField(max_length=200)
    hypotheses = models.JSONField(default=dict)
    resultat = models.JSONField(default=dict)
    retenue = models.BooleanField(default=False, help_text="Prévision officielle de l'exercice")
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-cree_le"]
