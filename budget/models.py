"""Lot 2 - Gestion budgétaire.

Une LigneBudgetaire est une identité stable sur l'exercice ; son crédit vient de
la Dotation de la version de budget active (initial puis rectificatifs validés),
ajustée par les virements de crédits appliqués. Les mouvements d'exécution
(engagement, liquidation, ordonnancement, paiement) s'attachent à la ligne."""
from django.contrib.auth.models import User
from django.db import models

NATURES = [("FONCTIONNEMENT", "Fonctionnement"), ("INVESTISSEMENT", "Investissement")]


class LigneBudgetaire(models.Model):
    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="lignes_budgetaires")
    code = models.CharField(max_length=30, blank=True)
    libelle = models.CharField(max_length=255)
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="lignes_budgetaires")
    service = models.ForeignKey("core.Service", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    nature = models.CharField(max_length=20, choices=NATURES, default="FONCTIONNEMENT")
    compte = models.ForeignKey("comptabilite_ecritures.CompteComptable", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                               help_text="Compte SYSCOHADA (classe 6 pour le fonctionnement, classe 2 pour l'investissement)")
    actif = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["exercice", "direction__nom", "code"]
        unique_together = [("exercice", "code")]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.code} {self.libelle}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.code:
            self.code = f"LB-{self.exercice.code}-{self.pk:04d}"
            super().save(update_fields=["code"])


class BudgetVersion(models.Model):
    TYPE_CHOICES = [("INITIAL", "Budget initial"), ("RECTIFICATIF", "Budget rectificatif")]
    STATUT_CHOICES = [
        ("BROUILLON", "Brouillon"),
        ("EN_VALIDATION", "En validation"),
        ("VALIDE", "Validé"),
        ("REJETE", "Rejeté"),
    ]

    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="budgets_versions")
    numero = models.PositiveSmallIntegerField(default=1)
    type_budget = models.CharField(max_length=15, choices=TYPE_CHOICES, default="INITIAL")
    libelle = models.CharField(max_length=200, blank=True)
    motif = models.TextField(blank=True, help_text="Justification (budget rectificatif)")
    statut = models.CharField(max_length=15, choices=STATUT_CHOICES, default="BROUILLON")
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    date_validation = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-exercice__date_debut", "-numero"]
        unique_together = [("exercice", "numero")]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.get_type_budget_display()} n°{self.numero} {self.exercice.code}"


class Dotation(models.Model):
    version = models.ForeignKey(BudgetVersion, on_delete=models.CASCADE, related_name="dotations")
    ligne = models.ForeignKey(LigneBudgetaire, on_delete=models.PROTECT, related_name="dotations")
    montant = models.DecimalField(max_digits=16, decimal_places=2, default=0)

    class Meta:
        unique_together = [("version", "ligne")]
        ordering = ["ligne__direction__nom", "ligne__code"]


class PropositionBudgetaire(models.Model):
    STATUT_CHOICES = [
        ("SOUMISE", "Soumise"),
        ("RETENUE", "Retenue"),
        ("AJUSTEE", "Retenue avec ajustement"),
        ("REJETEE", "Rejetée"),
        ("INTEGREE", "Intégrée au budget"),
    ]

    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="propositions_budgetaires")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="propositions_budgetaires")
    service = models.ForeignKey("core.Service", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    libelle = models.CharField(max_length=255)
    nature = models.CharField(max_length=20, choices=NATURES, default="FONCTIONNEMENT")
    compte = models.ForeignKey("comptabilite_ecritures.CompteComptable", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    montant_demande = models.DecimalField(max_digits=16, decimal_places=2)
    justification = models.TextField(blank=True)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="SOUMISE")
    montant_arbitre = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    commentaire_arbitrage = models.TextField(blank=True)
    soumis_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    arbitre_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    ligne = models.ForeignKey(LigneBudgetaire, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class VirementCredit(models.Model):
    STATUT_CHOICES = [("EN_VALIDATION", "En validation"), ("APPLIQUE", "Appliqué"), ("REJETE", "Rejeté")]

    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="virements")
    ligne_source = models.ForeignKey(LigneBudgetaire, on_delete=models.PROTECT, related_name="virements_emis")
    ligne_cible = models.ForeignKey(LigneBudgetaire, on_delete=models.PROTECT, related_name="virements_recus")
    montant = models.DecimalField(max_digits=16, decimal_places=2)
    motif = models.TextField()
    statut = models.CharField(max_length=15, choices=STATUT_CHOICES, default="EN_VALIDATION")
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    demandeur = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    applique_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class MouvementExecution(models.Model):
    TYPE_CHOICES = [
        ("ENGAGEMENT", "Engagement"),
        ("LIQUIDATION", "Liquidation"),
        ("ORDONNANCEMENT", "Ordonnancement"),
        ("PAIEMENT", "Paiement (communiqué par l'Agence comptable)"),
    ]

    ligne = models.ForeignKey(LigneBudgetaire, on_delete=models.PROTECT, related_name="mouvements")
    type_mouvement = models.CharField(max_length=15, choices=TYPE_CHOICES)
    montant = models.DecimalField(max_digits=16, decimal_places=2)
    date_mouvement = models.DateField()
    reference = models.CharField(max_length=100, blank=True)
    libelle = models.CharField(max_length=255, blank=True)
    saisi_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_mouvement", "-id"]
