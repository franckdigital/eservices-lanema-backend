from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models, transaction


class ExerciceBudgetaire(models.Model):
    """Exercice budgétaire et comptable. Seul un exercice OUVERT accepte des
    écritures (dépenses, recettes...). CLOS = plus d'écriture, réouverture
    possible ; VERROUILLE = définitif."""

    STATUT_CHOICES = [
        ("PREPARATION", "En préparation"),
        ("OUVERT", "Ouvert"),
        ("CLOS", "Clos"),
        ("VERROUILLE", "Verrouillé"),
    ]

    code = models.CharField(max_length=20, unique=True, help_text="Ex: 2026")
    libelle = models.CharField(max_length=200)
    date_debut = models.DateField()
    date_fin = models.DateField()
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default="PREPARATION")
    est_courant = models.BooleanField(default=False)
    date_cloture = models.DateTimeField(null=True, blank=True)
    cloture_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_debut"]

    def __str__(self) -> str:  # pragma: no cover
        return self.libelle or self.code

    @property
    def ouvert_aux_ecritures(self):
        return self.statut == "OUVERT"

    def save(self, *args, **kwargs):
        with transaction.atomic():
            super().save(*args, **kwargs)
            if self.est_courant:
                ExerciceBudgetaire.objects.exclude(pk=self.pk).filter(est_courant=True).update(est_courant=False)


class Devise(models.Model):
    code = models.CharField(max_length=10, unique=True, help_text="Code ISO: XOF, EUR, USD")
    libelle = models.CharField(max_length=100)
    symbole = models.CharField(max_length=10, blank=True)
    decimales = models.PositiveSmallIntegerField(default=0)
    est_devise_base = models.BooleanField(default=False)
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["-est_devise_base", "code"]

    def __str__(self) -> str:  # pragma: no cover
        return self.code

    def save(self, *args, **kwargs):
        with transaction.atomic():
            super().save(*args, **kwargs)
            if self.est_devise_base:
                Devise.objects.exclude(pk=self.pk).filter(est_devise_base=True).update(est_devise_base=False)


class TauxChange(models.Model):
    """Valeur d'une unité de la devise exprimée en devise de base, à une date."""

    devise = models.ForeignKey(Devise, on_delete=models.CASCADE, related_name="taux")
    date_effet = models.DateField()
    taux = models.DecimalField(max_digits=18, decimal_places=6)

    class Meta:
        ordering = ["-date_effet"]
        unique_together = ("devise", "date_effet")

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.devise.code} {self.date_effet}: {self.taux}"


class Tiers(models.Model):
    """Référentiel unique des fournisseurs et clients. Les anciennes tables
    (daaf_achats.Fournisseur, comptabilite_fournisseurs.FournisseurComptable,
    clients du labo) sont conservées et reliées par les champs `source_*`."""

    TYPE_CHOICES = [
        ("FOURNISSEUR", "Fournisseur"),
        ("CLIENT", "Client"),
        ("FOURNISSEUR_CLIENT", "Fournisseur et client"),
        ("AUTRE", "Autre (partenaire, bailleur...)"),
    ]

    code = models.CharField(max_length=20, unique=True, blank=True, null=True)
    type_tiers = models.CharField(max_length=20, choices=TYPE_CHOICES, default="FOURNISSEUR")
    raison_sociale = models.CharField(max_length=255)
    sigle = models.CharField(max_length=50, blank=True)
    ncc = models.CharField("N° compte contribuable", max_length=50, blank=True)
    rccm = models.CharField(max_length=100, blank=True)
    adresse = models.CharField(max_length=255, blank=True)
    ville = models.CharField(max_length=100, blank=True)
    pays = models.CharField(max_length=100, default="Côte d'Ivoire")
    telephone = models.CharField(max_length=50, blank=True)
    email = models.EmailField(blank=True)
    contact_nom = models.CharField(max_length=255, blank=True)
    banque = models.CharField(max_length=150, blank=True)
    rib = models.CharField(max_length=100, blank=True)
    compte_collectif = models.ForeignKey(
        "comptabilite_ecritures.CompteComptable", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        help_text="Compte collectif SYSCOHADA (401 fournisseurs, 411 clients)",
    )
    devise_defaut = models.ForeignKey(Devise, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    actif = models.BooleanField(default=True)
    bloque = models.BooleanField(default=False)
    motif_blocage = models.CharField(max_length=255, blank=True)

    # Liens vers les anciennes tables (conservées, synchronisées)
    source_fournisseur_achat = models.OneToOneField(
        "daaf_achats.Fournisseur", on_delete=models.SET_NULL, null=True, blank=True, related_name="tiers"
    )
    source_fournisseur_compta = models.OneToOneField(
        "comptabilite_fournisseurs.FournisseurComptable", on_delete=models.SET_NULL, null=True, blank=True, related_name="tiers"
    )
    source_client_user = models.OneToOneField(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="tiers_client")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["raison_sociale"]
        verbose_name_plural = "Tiers"

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.code} {self.raison_sociale}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.code:
            self.code = f"TIE-{self.pk:05d}"
            super().save(update_fields=["code"])


class Parametre(models.Model):
    TYPE_CHOICES = [("TEXT", "Texte"), ("INT", "Entier"), ("DECIMAL", "Décimal"), ("BOOL", "Booléen"), ("JSON", "JSON")]

    cle = models.CharField(max_length=100, unique=True)
    valeur = models.TextField(blank=True)
    type_valeur = models.CharField(max_length=10, choices=TYPE_CHOICES, default="TEXT")
    groupe = models.CharField(max_length=50, default="general")
    description = models.CharField(max_length=255, blank=True)
    modifie_le = models.DateTimeField(auto_now=True)
    modifie_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["groupe", "cle"]

    def __str__(self) -> str:  # pragma: no cover
        return self.cle

    def valeur_typee(self):
        v = self.valeur
        try:
            if self.type_valeur == "INT":
                return int(v)
            if self.type_valeur == "DECIMAL":
                return Decimal(v)
            if self.type_valeur == "BOOL":
                return str(v).strip().lower() in ("1", "true", "oui", "vrai", "yes")
            if self.type_valeur == "JSON":
                import json
                return json.loads(v)
        except (ValueError, ArithmeticError):
            return None
        return v
