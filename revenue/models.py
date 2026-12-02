"""Lot 4 - Recettes, devis et facturation.

Catalogue de prestations et tarifs -> devis (calcul automatique) -> titre de recette
-> transmission à l'Agence comptable -> prise en charge -> encaissement (reçu)
-> relances et suivi des créances. Les factures du laboratoire (module facturation,
déjà en production) peuvent être rattachées à un titre (option, désactivée par défaut)."""
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

CATEGORIES = [
    ("ESSAIS", "Essais et analyses"), ("ETALONNAGE", "Étalonnage et métrologie"), ("INSPECTION", "Inspection et contrôle"),
    ("FORMATION", "Formation"), ("AERONAUTIQUE", "Aéronautique"), ("AUTRE", "Autre activité"),
]


class Prestation(models.Model):
    code = models.CharField(max_length=20, unique=True, blank=True, null=True)
    libelle = models.CharField(max_length=255)
    categorie = models.CharField(max_length=15, choices=CATEGORIES, default="AUTRE")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="prestations")
    unite = models.CharField(max_length=40, default="unité")
    tva_taux = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, help_text="Vide = taux par défaut ; 0 = exonéré")
    compte = models.ForeignKey("comptabilite_ecritures.CompteComptable", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                               help_text="Compte de produit SYSCOHADA (ex. 706)")
    actif = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["categorie", "libelle"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.code} {self.libelle}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.code:
            self.code = f"PR-{self.pk:04d}"
            super().save(update_fields=["code"])

    def tarif_a(self, jour=None):
        jour = jour or timezone.localdate()
        t = self.tarifs.filter(date_effet__lte=jour).order_by("-date_effet", "-id").first()
        return t.montant_ht if t else None


class Tarif(models.Model):
    prestation = models.ForeignKey(Prestation, on_delete=models.CASCADE, related_name="tarifs")
    date_effet = models.DateField()
    montant_ht = models.DecimalField(max_digits=16, decimal_places=2)
    motif = models.CharField(max_length=255, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_effet", "-id"]
        unique_together = [("prestation", "date_effet")]


class Devis(models.Model):
    STATUT_CHOICES = [
        ("BROUILLON", "Brouillon"), ("EN_VALIDATION", "En validation"), ("VALIDE", "Validé"), ("ENVOYE", "Envoyé au client"),
        ("ACCEPTE", "Accepté par le client"), ("REFUSE", "Refusé par le client"), ("REJETE", "Rejeté"), ("FACTURE", "Facturé"), ("ANNULE", "Annulé"),
    ]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="devis_activites")
    tiers = models.ForeignKey("referentiels.Tiers", on_delete=models.PROTECT, related_name="devis")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="devis_activites")
    objet = models.CharField(max_length=255)
    notes = models.TextField(blank=True)
    date_devis = models.DateField(default=timezone.localdate)
    date_validite = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=15, choices=STATUT_CHOICES, default="BROUILLON")
    montant_ht = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    montant_remise = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    montant_tva = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    montant_ttc = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    motif_rejet = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name_plural = "Devis"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.numero:
            self.numero = f"DV-{self.exercice.code}-{self.pk:05d}"
            super().save(update_fields=["numero"])


class LigneDevis(models.Model):
    devis = models.ForeignKey(Devis, on_delete=models.CASCADE, related_name="lignes")
    prestation = models.ForeignKey(Prestation, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    libelle = models.CharField(max_length=255)
    quantite = models.DecimalField(max_digits=12, decimal_places=2, default=1)
    prix_unitaire_ht = models.DecimalField(max_digits=16, decimal_places=2)
    remise_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    tva_taux = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    montant_ht = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    montant_tva = models.DecimalField(max_digits=16, decimal_places=2, default=0)

    class Meta:
        ordering = ["id"]


class BordereauTitres(models.Model):
    """Bordereau de transmission de titres de recettes à l'Agence comptable."""

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="bordereaux_titres")
    transmis_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    date_transmission = models.DateField(default=timezone.localdate)
    observation = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.numero:
            self.numero = f"BTR-{self.exercice.code}-{self.pk:04d}"
            super().save(update_fields=["numero"])


class TitreRecette(models.Model):
    SOURCE_CHOICES = [("DEVIS", "Devis accepté"), ("FACTURE_LABO", "Facture du laboratoire"), ("MANUEL", "Saisie manuelle")]
    STATUT_CHOICES = [
        ("BROUILLON", "Brouillon"), ("EN_VALIDATION", "En validation"), ("EMIS", "Émis"), ("TRANSMIS_AC", "Transmis à l'Agence comptable"),
        ("REJETE_AC", "Rejeté par l'Agence comptable"), ("PRIS_EN_CHARGE", "Pris en charge"), ("ENCAISSE_PARTIEL", "Partiellement encaissé"),
        ("ENCAISSE", "Encaissé"), ("REJETE", "Rejeté"), ("ANNULE", "Annulé"),
    ]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    source = models.CharField(max_length=15, choices=SOURCE_CHOICES, default="MANUEL")
    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="titres_recette")
    tiers = models.ForeignKey("referentiels.Tiers", on_delete=models.PROTECT, related_name="titres_recette")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="titres_recette")
    prestation = models.ForeignKey(Prestation, on_delete=models.SET_NULL, null=True, blank=True, related_name="titres")
    devis = models.OneToOneField(Devis, on_delete=models.SET_NULL, null=True, blank=True, related_name="titre")
    facture_labo = models.OneToOneField("facturation.Facture", on_delete=models.SET_NULL, null=True, blank=True, related_name="titre_recette")
    libelle = models.CharField(max_length=255)
    montant_ht = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    montant_tva = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    montant_ttc = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    date_emission = models.DateField(default=timezone.localdate)
    date_echeance = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default="BROUILLON")
    acompte_autorise = models.BooleanField(default=False, help_text="Autorise des encaissements partiels (acomptes) avant le solde")
    montant_avoirs = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    montant_encaisse = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    bordereau = models.ForeignKey(BordereauTitres, on_delete=models.SET_NULL, null=True, blank=True, related_name="titres")
    pris_en_charge_le = models.DateField(null=True, blank=True)
    pris_en_charge_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    motif_rejet = models.TextField(blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    recette_kpi = models.OneToOneField("daaf_finance.Recette", on_delete=models.SET_NULL, null=True, blank=True, related_name="titre")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.numero:
            self.numero = f"TR-{self.exercice.code}-{self.pk:05d}"
            super().save(update_fields=["numero"])

    @property
    def montant_net(self):
        return self.montant_ttc - self.montant_avoirs

    @property
    def reste_a_encaisser(self):
        return max(self.montant_net - self.montant_encaisse, Decimal("0"))


class Encaissement(models.Model):
    MODE_CHOICES = [("ESPECES", "Espèces"), ("CHEQUE", "Chèque"), ("VIREMENT", "Virement"), ("MOBILE_MONEY", "Mobile money"), ("BON_COMMANDE", "Bon de commande")]

    titre = models.ForeignKey(TitreRecette, on_delete=models.PROTECT, related_name="encaissements")
    montant = models.DecimalField(max_digits=16, decimal_places=2)
    date_encaissement = models.DateField(default=timezone.localdate)
    mode = models.CharField(max_length=15, choices=MODE_CHOICES, default="VIREMENT")
    reference = models.CharField(max_length=100, blank=True)
    est_acompte = models.BooleanField(default=False)
    numero_recu = models.CharField(max_length=30, unique=True, blank=True, null=True)
    saisi_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_encaissement", "-id"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.numero_recu:
            self.numero_recu = f"REC-{self.titre.exercice.code}-{self.pk:05d}"
            super().save(update_fields=["numero_recu"])


class Avoir(models.Model):
    STATUT_CHOICES = [("EN_VALIDATION", "En validation"), ("APPLIQUE", "Appliqué"), ("REJETE", "Rejeté")]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    titre = models.ForeignKey(TitreRecette, on_delete=models.PROTECT, related_name="avoirs")
    montant = models.DecimalField(max_digits=16, decimal_places=2)
    motif = models.TextField()
    statut = models.CharField(max_length=15, choices=STATUT_CHOICES, default="EN_VALIDATION")
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    demandeur = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.numero:
            self.numero = f"AV-{self.titre.exercice.code}-{self.pk:04d}"
            super().save(update_fields=["numero"])


class Relance(models.Model):
    CANAL_CHOICES = [("EMAIL", "Email"), ("TELEPHONE", "Téléphone"), ("COURRIER", "Courrier"), ("WHATSAPP", "WhatsApp"), ("AUTRE", "Autre")]

    titre = models.ForeignKey(TitreRecette, on_delete=models.CASCADE, related_name="relances")
    niveau = models.PositiveSmallIntegerField(default=1)
    canal = models.CharField(max_length=10, choices=CANAL_CHOICES, default="EMAIL")
    message = models.TextField(blank=True)
    envoyee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    date_relance = models.DateField(default=timezone.localdate)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_relance", "-id"]
