"""Lot 5 - Trésorerie : comptes financiers (banque, Trésor, caisses), mouvements, rapprochement
bancaire, prévisions et alertes.

Les comptes bancaires et caisses réutilisent les modèles existants
(comptabilite_tresorerie, comptabilite_caisse), enrichis. L'Agent comptable conserve les
opérations (mouvements, relevés, rapprochements, caisses) ; la DAAF et le Service financier
disposent de la vision prévisionnelle."""
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


class LiaisonFlux(models.Model):
    """Rattache un flux métier (encaissement d'un titre de recette, paiement d'une dépense)
    au mouvement de trésorerie qui l'a réellement porté."""

    TYPE_CHOICES = [("ENCAISSEMENT", "Encaissement de recette"), ("PAIEMENT", "Paiement de dépense")]

    flux_type = models.CharField(max_length=15, choices=TYPE_CHOICES)
    flux_id = models.PositiveIntegerField()
    mouvement_bancaire = models.OneToOneField("comptabilite_tresorerie.MouvementBancaire", on_delete=models.CASCADE, null=True, blank=True, related_name="liaison")
    mouvement_caisse = models.OneToOneField("comptabilite_caisse.MouvementCaisse", on_delete=models.CASCADE, null=True, blank=True, related_name="liaison")
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("flux_type", "flux_id")]


class ReleveBancaire(models.Model):
    compte = models.ForeignKey("comptabilite_tresorerie.CompteBancaire", on_delete=models.PROTECT, related_name="releves")
    nom_fichier = models.CharField(max_length=255, blank=True)
    date_debut = models.DateField(null=True, blank=True)
    date_fin = models.DateField(null=True, blank=True)
    solde_initial = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    solde_final = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    importe_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class LigneReleve(models.Model):
    STATUT_CHOICES = [("A_TRAITER", "À traiter"), ("RAPPROCHEE", "Rapprochée"), ("ECART", "Écart justifié")]

    releve = models.ForeignKey(ReleveBancaire, on_delete=models.CASCADE, related_name="lignes")
    date_operation = models.DateField()
    libelle = models.CharField(max_length=255, blank=True)
    reference = models.CharField(max_length=100, blank=True)
    credit = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    debit = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    statut = models.CharField(max_length=12, choices=STATUT_CHOICES, default="A_TRAITER")
    mouvement = models.ForeignKey("comptabilite_tresorerie.MouvementBancaire", on_delete=models.SET_NULL, null=True, blank=True, related_name="lignes_releve")
    commentaire = models.TextField(blank=True)
    empreinte = models.CharField(max_length=64, blank=True, db_index=True)

    class Meta:
        ordering = ["date_operation", "id"]

    @property
    def montant(self):
        return self.credit or self.debit

    @property
    def sens(self):
        return "CREDIT" if self.credit else "DEBIT"


class Rapprochement(models.Model):
    STATUT_CHOICES = [("EN_COURS", "En cours"), ("VALIDE", "Validé"), ("VALIDE_AVEC_ECART", "Validé avec écart")]

    releve = models.OneToOneField(ReleveBancaire, on_delete=models.CASCADE, related_name="rapprochement")
    compte = models.ForeignKey("comptabilite_tresorerie.CompteBancaire", on_delete=models.PROTECT, related_name="rapprochements_treasury")
    date_arrete = models.DateField()
    solde_releve = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    solde_comptable = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    ecart = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    ecart_residuel = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default="EN_COURS")
    commentaire = models.TextField(blank=True)
    valide_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class ArreteCaisse(models.Model):
    """Comptage physique de la caisse comparé à l'encaisse théorique."""

    caisse = models.ForeignKey("comptabilite_caisse.Caisse", on_delete=models.PROTECT, related_name="arretes")
    date_arrete = models.DateField(default=timezone.localdate)
    solde_theorique = models.DecimalField(max_digits=16, decimal_places=2)
    solde_compte = models.DecimalField(max_digits=16, decimal_places=2)
    ecart = models.DecimalField(max_digits=16, decimal_places=2)
    observation = models.TextField(blank=True)
    arrete_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_arrete", "-id"]


class VirementInterne(models.Model):
    """Transfert entre deux comptes ou caisses (versement en banque, approvisionnement de caisse...)."""

    montant = models.DecimalField(max_digits=16, decimal_places=2)
    date_virement = models.DateField(default=timezone.localdate)
    motif = models.CharField(max_length=255, blank=True)
    compte_source = models.ForeignKey("comptabilite_tresorerie.CompteBancaire", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    caisse_source = models.ForeignKey("comptabilite_caisse.Caisse", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    compte_cible = models.ForeignKey("comptabilite_tresorerie.CompteBancaire", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    caisse_cible = models.ForeignKey("comptabilite_caisse.Caisse", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_virement", "-id"]


class PrevisionManuelle(models.Model):
    """Élément d'échéancier saisi à la main (loyer, impôt, subvention attendue...) en complément des
    échéanciers calculés automatiquement (titres de recettes, dépenses en circuit, récurrentes)."""

    SENS_CHOICES = [("ENCAISSEMENT", "Encaissement attendu"), ("DECAISSEMENT", "Décaissement prévu")]
    STATUT_CHOICES = [("PREVU", "Prévu"), ("REALISE", "Réalisé"), ("ANNULE", "Annulé")]

    sens = models.CharField(max_length=15, choices=SENS_CHOICES)
    date_prevue = models.DateField()
    montant = models.DecimalField(max_digits=16, decimal_places=2)
    libelle = models.CharField(max_length=255)
    categorie = models.CharField(max_length=60, blank=True)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="PREVU")
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date_prevue", "id"]
