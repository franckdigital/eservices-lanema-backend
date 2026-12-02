"""Lot 3 - Gestion des dépenses : du besoin au paiement par l'Agence comptable.

Chaîne : besoin -> validation du responsable de service -> contrôle budgétaire DAAF
-> engagement -> commande -> certification du service fait -> liquidation
-> ordonnancement (validé DAAF) -> transmission à l'Agence comptable
-> prise en charge -> paiement. Les engagements, liquidations, ordonnancements et
paiements alimentent l'exécution budgétaire du Lot 2 (budget.MouvementExecution)."""
from django.contrib.auth.models import User
from django.db import models

TYPES = [
    ("ACHAT", "Achat de biens"),
    ("PRESTATION", "Prestation de services"),
    ("MISSION", "Mission"),
    ("FONCTIONNEMENT", "Dépense de fonctionnement"),
]


class DossierDepense(models.Model):
    STATUT_CHOICES = [
        ("BROUILLON", "Brouillon"),
        ("EN_VALIDATION", "En validation"),
        ("VALIDE", "Validé - à engager"),
        ("ENGAGE", "Engagé"),
        ("COMMANDE", "Commandé"),
        ("SERVICE_FAIT", "Service fait certifié"),
        ("LIQUIDE", "Liquidé"),
        ("EN_ORDONNANCEMENT", "En ordonnancement"),
        ("ORDONNANCE", "Ordonnancé"),
        ("TRANSMIS_AC", "Transmis à l'Agence comptable"),
        ("PRIS_EN_CHARGE", "Pris en charge"),
        ("PAYE", "Payé"),
        ("REJETE", "Rejeté"),
        ("REJETE_AC", "Rejeté par l'Agence comptable"),
        ("ANNULE", "Annulé"),
    ]

    numero = models.CharField(max_length=30, blank=True, unique=True, null=True)
    type_depense = models.CharField(max_length=15, choices=TYPES, default="ACHAT")
    objet = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    justification = models.TextField(blank=True)
    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="dossiers_depense")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="dossiers_depense")
    service = models.ForeignKey("core.Service", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    demandeur = models.ForeignKey(User, on_delete=models.PROTECT, related_name="dossiers_depense")
    montant_estime = models.DecimalField(max_digits=16, decimal_places=2)
    ligne = models.ForeignKey("budget.LigneBudgetaire", on_delete=models.PROTECT, null=True, blank=True, related_name="dossiers_depense")
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default="BROUILLON")
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    soumis_le = models.DateTimeField(null=True, blank=True)

    # Engagement
    numero_engagement = models.CharField(max_length=30, blank=True)
    montant_engage = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    engage_le = models.DateField(null=True, blank=True)
    engage_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    # Commande et livraison
    fournisseur = models.ForeignKey("referentiels.Tiers", on_delete=models.PROTECT, null=True, blank=True, related_name="dossiers_depense")
    marche = models.ForeignKey("procurement.Marche", on_delete=models.PROTECT, null=True, blank=True, related_name="dossiers_depense")
    reference_commande = models.CharField(max_length=100, blank=True)
    date_commande = models.DateField(null=True, blank=True)
    date_livraison_prevue = models.DateField(null=True, blank=True)

    # Certification du service fait
    service_fait_le = models.DateField(null=True, blank=True)
    service_fait_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    service_fait_montant = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    service_fait_commentaire = models.TextField(blank=True)

    # Liquidation (facture du fournisseur)
    facture_numero = models.CharField(max_length=100, blank=True)
    facture_date = models.DateField(null=True, blank=True)
    montant_liquide = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    liquide_le = models.DateField(null=True, blank=True)

    # Ordonnancement
    numero_ordonnancement = models.CharField(max_length=30, blank=True)
    ordonnance_le = models.DateField(null=True, blank=True)
    montant_ordonnance = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)

    # Transmission, prise en charge, paiement
    transmission = models.ForeignKey("TransmissionAC", on_delete=models.SET_NULL, null=True, blank=True, related_name="dossiers")
    pris_en_charge_le = models.DateField(null=True, blank=True)
    pris_en_charge_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    motif_rejet = models.TextField(blank=True)
    reference_paiement = models.CharField(max_length=100, blank=True)
    date_paiement = models.DateField(null=True, blank=True)
    montant_paye = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)

    # Lien avec le suivi KPI DAAF existant (daaf_finance.Depense)
    depense_kpi = models.OneToOneField("daaf_finance.Depense", on_delete=models.SET_NULL, null=True, blank=True, related_name="dossier")
    recurrence = models.ForeignKey("DepenseRecurrente", on_delete=models.SET_NULL, null=True, blank=True, related_name="dossiers")

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.numero} {self.objet}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.numero:
            self.numero = f"DEP-{self.exercice.code}-{self.pk:05d}"
            super().save(update_fields=["numero"])


class HistoriqueDossier(models.Model):
    """Journal métier du dossier (chaque étape franchie) : sert de frise chronologique."""

    dossier = models.ForeignKey(DossierDepense, on_delete=models.CASCADE, related_name="historique")
    action = models.CharField(max_length=40)
    libelle = models.CharField(max_length=255)
    acteur = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    commentaire = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class PieceDossier(models.Model):
    TYPE_CHOICES = [
        ("BESOIN", "Expression du besoin"), ("DEVIS", "Devis / proforma"), ("BON_COMMANDE", "Bon de commande"),
        ("BORDEREAU_LIVRAISON", "Bordereau de livraison"), ("ATTESTATION", "Attestation de service fait"),
        ("FACTURE", "Facture"), ("ORDONNANCEMENT", "Ordonnancement / mandat"), ("PAIEMENT", "Preuve de paiement"), ("AUTRE", "Autre"),
    ]

    dossier = models.ForeignKey(DossierDepense, on_delete=models.CASCADE, related_name="pieces")
    type_piece = models.CharField(max_length=25, choices=TYPE_CHOICES, default="AUTRE")
    libelle = models.CharField(max_length=200, blank=True)
    fichier = models.FileField(upload_to="depenses/pieces/%Y/%m/")
    ajoute_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class TransmissionAC(models.Model):
    """Bordereau de transmission de dossiers ordonnancés à l'Agence comptable."""

    numero = models.CharField(max_length=30, blank=True, unique=True, null=True)
    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="transmissions_ac")
    transmis_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    date_transmission = models.DateField()
    observation = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.numero:
            self.numero = f"BT-{self.exercice.code}-{self.pk:04d}"
            super().save(update_fields=["numero"])


class DepenseRecurrente(models.Model):
    PERIODICITE_CHOICES = [("MENSUELLE", "Mensuelle"), ("TRIMESTRIELLE", "Trimestrielle"), ("ANNUELLE", "Annuelle")]

    libelle = models.CharField(max_length=255)
    type_depense = models.CharField(max_length=15, choices=TYPES, default="FONCTIONNEMENT")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="+")
    demandeur = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    ligne = models.ForeignKey("budget.LigneBudgetaire", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    fournisseur = models.ForeignKey("referentiels.Tiers", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    montant = models.DecimalField(max_digits=16, decimal_places=2)
    periodicite = models.CharField(max_length=15, choices=PERIODICITE_CHOICES, default="MENSUELLE")
    prochaine_echeance = models.DateField()
    actif = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["prochaine_echeance"]
