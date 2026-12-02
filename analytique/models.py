"""Lot 11 - Gestion financière des projets et comptabilité analytique.

Projets financés : partenaires, conventions, tranches de financement, budget par projet, dépenses imputées (éligibles ou non), justificatifs, rapports.
Comptabilité analytique : centres de coûts (principaux et de support), affectation des charges (dépenses, paie, amortissements, consommations de stock),
répartition des centres de support par clés, coût standard des prestations et contribution économique par laboratoire.
"""
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models

D0 = Decimal("0")


class CentreCout(models.Model):
    TYPES = [("LABORATOIRE", "Laboratoire"), ("DIRECTION", "Direction opérationnelle"), ("SUPPORT", "Service de support"), ("PROJET", "Projet"), ("AUTRE", "Autre")]

    code = models.CharField(max_length=20, unique=True)
    libelle = models.CharField(max_length=150)
    type_centre = models.CharField(max_length=12, choices=TYPES, default="DIRECTION")
    principal = models.BooleanField(default=True, help_text="Centre principal (produit des prestations) ; un centre de support est réparti sur les autres")
    direction = models.ForeignKey("core.Direction", on_delete=models.SET_NULL, null=True, blank=True, related_name="centres_cout")
    laboratoire = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.SET_NULL, null=True, blank=True, related_name="centres_cout")
    centre_defaut = models.BooleanField(default=False, help_text="Centre qui reçoit par défaut les charges et recettes de sa direction")
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):  # pragma: no cover
        return f"{self.code} {self.libelle}"


class CleRepartition(models.Model):
    """Répartition d'un centre de support vers d'autres centres (pourcentages)."""

    centre_source = models.ForeignKey(CentreCout, on_delete=models.CASCADE, related_name="cles")
    centre_cible = models.ForeignKey(CentreCout, on_delete=models.CASCADE, related_name="+")
    pourcentage = models.DecimalField(max_digits=6, decimal_places=2)
    base = models.CharField("Base de répartition", max_length=150, blank=True, help_text="Ex. effectifs, surface, temps passé")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["centre_source", "centre_cible"], name="uniq_cle_repartition")]


class PartenaireFinancier(models.Model):
    TYPES = [("BAILLEUR", "Bailleur de fonds"), ("ETAT", "État"), ("COLLECTIVITE", "Collectivité"), ("ENTREPRISE", "Entreprise"), ("ONG", "ONG / fondation"), ("AUTRE", "Autre")]

    nom = models.CharField(max_length=200)
    sigle = models.CharField(max_length=40, blank=True)
    type_partenaire = models.CharField(max_length=12, choices=TYPES, default="BAILLEUR")
    tiers = models.ForeignKey("referentiels.Tiers", on_delete=models.SET_NULL, null=True, blank=True, related_name="partenaires_financiers")
    pays = models.CharField(max_length=80, blank=True)
    contact = models.CharField(max_length=200, blank=True)
    email = models.EmailField(blank=True)
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["nom"]


class ProjetFinance(models.Model):
    STATUTS = [("PREPARATION", "En préparation"), ("EN_COURS", "En cours"), ("SUSPENDU", "Suspendu"), ("CLOTURE", "Clôturé")]

    code = models.CharField(max_length=30, unique=True, blank=True, null=True)
    intitule = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="projets_finances")
    responsable = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="projets_finances")
    projet_operationnel = models.ForeignKey("projet.Projet", on_delete=models.SET_NULL, null=True, blank=True, related_name="projets_finances")
    centre = models.OneToOneField(CentreCout, on_delete=models.PROTECT, null=True, blank=True, related_name="projet")
    date_debut = models.DateField()
    date_fin = models.DateField()
    statut = models.CharField(max_length=12, choices=STATUTS, default="PREPARATION")
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_debut", "-id"]


class Convention(models.Model):
    STATUTS = [("SIGNEE", "Signée"), ("EN_COURS", "En cours"), ("CLOTUREE", "Clôturée"), ("RESILIEE", "Résiliée")]

    projet = models.ForeignKey(ProjetFinance, on_delete=models.CASCADE, related_name="conventions")
    partenaire = models.ForeignKey(PartenaireFinancier, on_delete=models.PROTECT, related_name="conventions")
    reference = models.CharField(max_length=100)
    objet = models.CharField(max_length=255, blank=True)
    date_signature = models.DateField()
    date_fin = models.DateField(null=True, blank=True)
    montant = models.DecimalField("Montant du financement (FCFA)", max_digits=16, decimal_places=2)
    devise_origine = models.CharField(max_length=10, blank=True, help_text="Devise de la convention si différente (montant converti en FCFA)")
    taux_frais_gestion = models.DecimalField("Frais de gestion autorisés (%)", max_digits=5, decimal_places=2, default=D0)
    conditions = models.TextField(blank=True, help_text="Conditions de décaissement et d'éligibilité")
    statut = models.CharField(max_length=10, choices=STATUTS, default="SIGNEE")

    class Meta:
        ordering = ["date_signature", "id"]


class TrancheFinancement(models.Model):
    STATUTS = [("PREVUE", "Prévue"), ("APPELEE", "Appel de fonds envoyé"), ("RECUE", "Reçue"), ("ANNULEE", "Annulée")]

    convention = models.ForeignKey(Convention, on_delete=models.CASCADE, related_name="tranches")
    numero = models.PositiveSmallIntegerField()
    montant_prevu = models.DecimalField(max_digits=16, decimal_places=2)
    date_prevue = models.DateField(null=True, blank=True)
    condition = models.CharField(max_length=255, blank=True, help_text="Ex. rapport financier de la tranche précédente")
    statut = models.CharField(max_length=8, choices=STATUTS, default="PREVUE")
    date_appel = models.DateField(null=True, blank=True)
    date_reception = models.DateField(null=True, blank=True)
    montant_recu = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    reference_reception = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["convention", "numero"]
        constraints = [models.UniqueConstraint(fields=["convention", "numero"], name="uniq_tranche")]


class LigneBudgetProjet(models.Model):
    CATEGORIES = [("PERSONNEL", "Personnel"), ("EQUIPEMENT", "Équipements"), ("FONCTIONNEMENT", "Fonctionnement"), ("MISSIONS", "Missions et déplacements"),
                  ("PRESTATIONS", "Prestations et sous-traitance"), ("FORMATION", "Formation"), ("FRAIS_GESTION", "Frais de gestion"), ("AUTRE", "Autre")]

    projet = models.ForeignKey(ProjetFinance, on_delete=models.CASCADE, related_name="lignes_budget")
    categorie = models.CharField(max_length=15, choices=CATEGORIES)
    libelle = models.CharField(max_length=200)
    montant_prevu = models.DecimalField(max_digits=16, decimal_places=2)
    convention = models.ForeignKey(Convention, on_delete=models.SET_NULL, null=True, blank=True, related_name="lignes_budget", help_text="Source de financement")

    class Meta:
        ordering = ["categorie", "id"]


class AffectationAnalytique(models.Model):
    """Affectation d'une dépense (Lot 3) à un centre de coûts, et éventuellement à un projet et une ligne de son budget."""

    dossier = models.ForeignKey("expenses.DossierDepense", on_delete=models.CASCADE, related_name="affectations_analytiques")
    centre = models.ForeignKey(CentreCout, on_delete=models.PROTECT, related_name="affectations")
    projet = models.ForeignKey(ProjetFinance, on_delete=models.PROTECT, null=True, blank=True, related_name="affectations")
    ligne_projet = models.ForeignKey(LigneBudgetProjet, on_delete=models.SET_NULL, null=True, blank=True, related_name="affectations")
    pourcentage = models.DecimalField(max_digits=6, decimal_places=2)
    eligible = models.BooleanField(default=True, help_text="Dépense éligible au financement du partenaire")
    motif_ineligibilite = models.CharField(max_length=255, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["dossier", "centre", "projet"], name="uniq_affectation")]


class PieceProjet(models.Model):
    TYPES = [("CONVENTION", "Convention signée"), ("RAPPORT_FINANCIER", "Rapport financier"), ("RAPPORT_TECHNIQUE", "Rapport technique"), ("APPEL_FONDS", "Appel de fonds"),
             ("JUSTIFICATIF", "Justificatif de dépense"), ("AUDIT", "Rapport d'audit"), ("AUTRE", "Autre")]

    projet = models.ForeignKey(ProjetFinance, on_delete=models.CASCADE, related_name="pieces")
    type_piece = models.CharField(max_length=18, choices=TYPES, default="AUTRE")
    libelle = models.CharField(max_length=200)
    fichier = models.FileField(upload_to="projets/%Y/")
    ajoute_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    ajoute_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-ajoute_le"]


class CoutStandard(models.Model):
    """Fiche de coût standard d'une prestation (Lot 4) pour un exercice."""

    prestation = models.ForeignKey("revenue.Prestation", on_delete=models.CASCADE, related_name="couts_standard")
    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="couts_standard")
    centre = models.ForeignKey(CentreCout, on_delete=models.SET_NULL, null=True, blank=True, related_name="couts_standard")
    taux_frais_generaux = models.DecimalField("Frais généraux (% des coûts directs)", max_digits=5, decimal_places=2, default=D0)
    commentaire = models.CharField(max_length=255, blank=True)
    mis_a_jour_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    mis_a_jour_le = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["prestation", "exercice"], name="uniq_cout_standard")]


class ComposantCout(models.Model):
    TYPES = [("MAIN_OEUVRE", "Main-d'œuvre"), ("CONSOMMABLE", "Consommables et réactifs"), ("EQUIPEMENT", "Utilisation d'équipement"), ("SOUS_TRAITANCE", "Sous-traitance"), ("AUTRE", "Autre")]

    cout = models.ForeignKey(CoutStandard, on_delete=models.CASCADE, related_name="composants")
    type_composant = models.CharField(max_length=15, choices=TYPES)
    libelle = models.CharField(max_length=200)
    quantite = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("1"))
    cout_unitaire = models.DecimalField(max_digits=14, decimal_places=2, default=D0, help_text="Ignoré si un article de stock est indiqué (coût moyen pondéré)")
    article = models.ForeignKey("inventory.ArticleStock", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    immobilisation = models.ForeignKey("assets.Immobilisation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                       help_text="Équipement : coût par utilisation = dotation annuelle / nombre d'utilisations annuel")
    utilisations_annuelles = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["type_composant", "id"]
