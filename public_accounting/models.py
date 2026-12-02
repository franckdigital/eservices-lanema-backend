"""Lot 6 - Comptabilité publique et générale de l'Agent comptable.

⚠ Modèle comptable PROVISOIRE : les règles (comptes de génération, clôture, états de synthèse)
sont des hypothèses de travail fondées sur le SYSCOHADA révisé. Elles doivent être validées par
l'Agent comptable avant toute mise en production (cf. document de cadrage du lot 6).

Écritures à lignes équilibrées (partie double), périodes comptables, lettrage, génération
automatique depuis les lots 3, 4 et 5, compte financier."""
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


class PeriodeComptable(models.Model):
    STATUT_CHOICES = [("OUVERTE", "Ouverte"), ("CLOTUREE", "Clôturée")]

    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="periodes_comptables")
    code = models.CharField(max_length=10, help_text="AAAA-MM")
    date_debut = models.DateField()
    date_fin = models.DateField()
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="OUVERTE")
    cloturee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cloturee_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["date_debut"]
        unique_together = [("exercice", "code")]

    def __str__(self) -> str:  # pragma: no cover
        return self.code


class ParametrageComptable(models.Model):
    """Comptes utilisés par la génération automatique des écritures (paramétrage des écritures)."""

    cle = models.CharField(max_length=40, unique=True)
    libelle = models.CharField(max_length=200)
    compte = models.ForeignKey("comptabilite_ecritures.CompteComptable", on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["cle"]


class Ecriture(models.Model):
    STATUT_CHOICES = [("BROUILLON", "Brouillon"), ("VALIDEE", "Validée")]
    ORIGINE_CHOICES = [("MANUELLE", "Saisie manuelle"), ("AUTO", "Générée automatiquement"), ("REGULARISATION", "Régularisation"), ("CLOTURE", "Opération de clôture"),
                       ("A_NOUVEAU", "À-nouveau"), ("EXTOURNE", "Extourne")]

    numero = models.CharField(max_length=30, blank=True, default="", db_index=True)
    journal = models.ForeignKey("comptabilite_ecritures.JournalComptable", on_delete=models.PROTECT, related_name="ecritures_lot6")
    periode = models.ForeignKey(PeriodeComptable, on_delete=models.PROTECT, related_name="ecritures")
    date_ecriture = models.DateField()
    libelle = models.CharField(max_length=255)
    reference_piece = models.CharField(max_length=120, blank=True)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="BROUILLON")
    origine = models.CharField(max_length=15, choices=ORIGINE_CHOICES, default="MANUELLE")
    source_type = models.CharField(max_length=40, blank=True, db_index=True)
    source_id = models.PositiveIntegerField(null=True, blank=True)
    extourne_de = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="extournes")
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date_ecriture", "id"]

    def __str__(self) -> str:  # pragma: no cover
        return self.numero or f"Brouillon #{self.pk}"

    @property
    def total_debit(self):
        return sum((l.debit for l in self.lignes.all()), 0)

    @property
    def total_credit(self):
        return sum((l.credit for l in self.lignes.all()), 0)


class LigneEcriture(models.Model):
    ecriture = models.ForeignKey(Ecriture, on_delete=models.CASCADE, related_name="lignes")
    compte = models.ForeignKey("comptabilite_ecritures.CompteComptable", on_delete=models.PROTECT, related_name="lignes_lot6")
    tiers = models.ForeignKey("referentiels.Tiers", on_delete=models.PROTECT, null=True, blank=True, related_name="lignes_ecriture")
    libelle = models.CharField(max_length=255, blank=True)
    debit = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    credit = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    lettrage = models.CharField(max_length=6, blank=True, db_index=True)
    lettre_le = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["id"]


class PoursuiteRecouvrement(models.Model):
    """Suivi des poursuites sur un titre de recette impayé (procédures à valider avec l'Agent comptable)."""

    ETAPE_CHOICES = [
        ("RELANCE_AMIABLE", "Relance amiable"), ("MISE_EN_DEMEURE", "Mise en demeure"), ("COMMANDEMENT", "Commandement de payer"),
        ("CONTENTIEUX", "Contentieux"), ("ADMISSION_NON_VALEUR", "Admission en non-valeur"), ("REGLE", "Régularisé"),
    ]

    titre = models.ForeignKey("revenue.TitreRecette", on_delete=models.CASCADE, related_name="poursuites")
    etape = models.CharField(max_length=25, choices=ETAPE_CHOICES)
    date_etape = models.DateField(default=timezone.localdate)
    observation = models.TextField(blank=True)
    par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_etape", "-id"]


class CompteFinancier(models.Model):
    STATUT_CHOICES = [("EN_PREPARATION", "En préparation"), ("ARRETE", "Arrêté (figé)"), ("TRANSMIS", "Transmis")]

    exercice = models.OneToOneField("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="compte_financier")
    statut = models.CharField(max_length=15, choices=STATUT_CHOICES, default="EN_PREPARATION")
    snapshot = models.JSONField(null=True, blank=True, help_text="États de synthèse figés à l'arrêté")
    arrete_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    arrete_le = models.DateTimeField(null=True, blank=True)
    observation = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class AnnexeCompteFinancier(models.Model):
    STATUT_CHOICES = [("A_COLLECTER", "À collecter"), ("COLLECTEE", "Collectée"), ("NON_APPLICABLE", "Non applicable")]

    compte_financier = models.ForeignKey(CompteFinancier, on_delete=models.CASCADE, related_name="annexes")
    rubrique = models.CharField(max_length=200)
    statut = models.CharField(max_length=15, choices=STATUT_CHOICES, default="A_COLLECTER")
    commentaire = models.TextField(blank=True)
    fichier = models.FileField(upload_to="compte_financier/annexes/%Y/", null=True, blank=True)
    maj_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    maj_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]


class TransmissionCompteFinancier(models.Model):
    compte_financier = models.ForeignKey(CompteFinancier, on_delete=models.CASCADE, related_name="transmissions")
    destinataire = models.CharField(max_length=255)
    reference = models.CharField(max_length=120, blank=True)
    date_transmission = models.DateField(default=timezone.localdate)
    observation = models.TextField(blank=True)
    transmis_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_transmission", "-id"]
