"""Lot 9 - Stocks et approvisionnements.

Magasins, catalogue d'articles (fournitures, consommables, réactifs, produits chimiques), niveaux par magasin valorisés au coût moyen pondéré,
lots et dates de péremption (sortie en péremption la plus proche d'abord), bons d'entrée, de sortie et de transfert, demandes d'approvisionnement,
inventaires avec ajustements, alertes et suivi des consommations par service.
Les anciens modules `stock` (laboratoire) et `daaf_stock` sont conservés ; leurs articles se reprennent par `importer_stock_existant`.
"""
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models

D0 = Decimal("0")


class Magasin(models.Model):
    TYPE_CHOICES = [("ADMIN", "Magasin administratif"), ("LABO", "Magasin technique / laboratoire"), ("MIXTE", "Mixte")]

    code = models.CharField(max_length=20, unique=True)
    nom = models.CharField(max_length=150)
    type_magasin = models.CharField(max_length=6, choices=TYPE_CHOICES, default="ADMIN")
    direction = models.ForeignKey("core.Direction", on_delete=models.SET_NULL, null=True, blank=True, related_name="magasins")
    responsable = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="magasins_geres")
    agents = models.ManyToManyField(User, blank=True, related_name="magasins_agents")
    adresse = models.CharField(max_length=255, blank=True)
    actif = models.BooleanField(default=True)
    source_entrepot = models.OneToOneField("stock.Entrepot", on_delete=models.SET_NULL, null=True, blank=True, related_name="magasin_financier")

    class Meta:
        ordering = ["code"]

    def __str__(self):  # pragma: no cover
        return f"{self.code} {self.nom}"


class CategorieStock(models.Model):
    FAMILLES = [("FOURNITURE", "Fournitures"), ("CONSOMMABLE", "Consommables"), ("REACTIF", "Réactifs"), ("PRODUIT_CHIMIQUE", "Produits chimiques"),
                ("ADMIN", "Articles administratifs"), ("AUTRE", "Autre")]

    code = models.CharField(max_length=20, unique=True)
    libelle = models.CharField(max_length=150)
    famille = models.CharField(max_length=18, choices=FAMILLES, default="FOURNITURE")
    compte_stock = models.ForeignKey("comptabilite_ecritures.CompteComptable", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    gere_par_lots = models.BooleanField(default=False, help_text="Suivi par lot et date de péremption (réactifs, produits chimiques)")
    peremption_obligatoire = models.BooleanField(default=False)
    dangereux = models.BooleanField(default=False)
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]


class ArticleStock(models.Model):
    reference = models.CharField(max_length=40, unique=True, blank=True, null=True)
    designation = models.CharField(max_length=255)
    categorie = models.ForeignKey(CategorieStock, on_delete=models.PROTECT, related_name="articles")
    unite = models.CharField(max_length=30, default="Unité")
    description = models.TextField(blank=True)
    prix_reference = models.DecimalField("Prix de référence", max_digits=14, decimal_places=2, default=D0)
    seuil_reappro = models.DecimalField("Seuil de réapprovisionnement", max_digits=14, decimal_places=3, default=D0)
    quantite_reappro = models.DecimalField("Quantité habituelle à commander", max_digits=14, decimal_places=3, default=D0)
    stock_minimum = models.DecimalField("Stock de sécurité", max_digits=14, decimal_places=3, default=D0)
    delai_alerte_peremption = models.PositiveIntegerField(null=True, blank=True, help_text="Jours avant péremption (défaut : paramètre stock_alerte_peremption_jours)")
    fournisseur_habituel = models.ForeignKey("referentiels.Tiers", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    fiche_securite = models.CharField("Fiche de données de sécurité (référence)", max_length=255, blank=True)
    actif = models.BooleanField(default=True)
    source_stock_labo = models.OneToOneField("stock.Article", on_delete=models.SET_NULL, null=True, blank=True, related_name="article_financier")
    source_stock_admin = models.OneToOneField("daaf_stock.ArticleStock", on_delete=models.SET_NULL, null=True, blank=True, related_name="article_financier")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["designation"]

    @property
    def gere_par_lots(self):
        return self.categorie.gere_par_lots

    def __str__(self):  # pragma: no cover
        return f"{self.reference} {self.designation}"


class NiveauStock(models.Model):
    """Quantité et valeur d'un article dans un magasin (coût moyen pondéré = valeur / quantité)."""

    magasin = models.ForeignKey(Magasin, on_delete=models.PROTECT, related_name="niveaux")
    article = models.ForeignKey(ArticleStock, on_delete=models.PROTECT, related_name="niveaux")
    quantite = models.DecimalField(max_digits=14, decimal_places=3, default=D0)
    valeur = models.DecimalField(max_digits=16, decimal_places=2, default=D0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["magasin", "article"], name="uniq_niveau_magasin_article")]

    @property
    def cout_moyen(self):
        return (self.valeur / self.quantite) if self.quantite else D0


class LotStock(models.Model):
    STATUT_CHOICES = [("ACTIF", "Actif"), ("QUARANTAINE", "En quarantaine"), ("EPUISE", "Épuisé")]

    magasin = models.ForeignKey(Magasin, on_delete=models.PROTECT, related_name="lots")
    article = models.ForeignKey(ArticleStock, on_delete=models.PROTECT, related_name="lots")
    numero_lot = models.CharField(max_length=100)
    date_reception = models.DateField()
    date_peremption = models.DateField(null=True, blank=True)
    quantite_initiale = models.DecimalField(max_digits=14, decimal_places=3)
    quantite = models.DecimalField(max_digits=14, decimal_places=3)
    cout_unitaire = models.DecimalField(max_digits=14, decimal_places=4, default=D0)
    statut = models.CharField(max_length=12, choices=STATUT_CHOICES, default="ACTIF")
    motif_quarantaine = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["date_peremption", "date_reception", "id"]
        constraints = [models.UniqueConstraint(fields=["magasin", "article", "numero_lot"], name="uniq_lot_par_magasin")]


class MouvementStock(models.Model):
    """Journal immuable des mouvements. `sens` vaut +1 (entrée) ou -1 (sortie)."""

    TYPE_CHOICES = [
        ("ENTREE", "Entrée"), ("SORTIE", "Sortie (consommation)"), ("TRANSFERT_SORTIE", "Transfert - sortie"), ("TRANSFERT_ENTREE", "Transfert - entrée"),
        ("AJUSTEMENT_PLUS", "Ajustement d'inventaire (+)"), ("AJUSTEMENT_MOINS", "Ajustement d'inventaire (-)"), ("REBUT", "Mise au rebut"),
    ]

    date_mouvement = models.DateField()
    cree_le = models.DateTimeField(auto_now_add=True)
    type_mouvement = models.CharField(max_length=18, choices=TYPE_CHOICES)
    sens = models.SmallIntegerField()
    magasin = models.ForeignKey(Magasin, on_delete=models.PROTECT, related_name="mouvements")
    article = models.ForeignKey(ArticleStock, on_delete=models.PROTECT, related_name="mouvements")
    lot = models.ForeignKey(LotStock, on_delete=models.PROTECT, null=True, blank=True, related_name="mouvements")
    quantite = models.DecimalField(max_digits=14, decimal_places=3)
    cout_unitaire = models.DecimalField(max_digits=14, decimal_places=4)
    valeur = models.DecimalField(max_digits=16, decimal_places=2)
    quantite_apres = models.DecimalField(max_digits=14, decimal_places=3)
    valeur_apres = models.DecimalField(max_digits=16, decimal_places=2)
    document_type = models.CharField(max_length=20, blank=True)
    document_id = models.PositiveIntegerField(null=True, blank=True)
    document_numero = models.CharField(max_length=40, blank=True)
    direction = models.ForeignKey("core.Direction", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", help_text="Service bénéficiaire (sorties)")
    par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["-date_mouvement", "-id"]


class BonEntree(models.Model):
    ORIGINES = [("ACHAT", "Achat"), ("DON", "Don"), ("RETOUR", "Retour de service"), ("REPRISE", "Reprise de stock existant"), ("AUTRE", "Autre")]
    STATUT_CHOICES = [("BROUILLON", "Brouillon"), ("VALIDE", "Validé"), ("ANNULE", "Annulé")]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    magasin = models.ForeignKey(Magasin, on_delete=models.PROTECT, related_name="bons_entree")
    date_entree = models.DateField()
    origine = models.CharField(max_length=8, choices=ORIGINES, default="ACHAT")
    fournisseur = models.ForeignKey("referentiels.Tiers", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    reference_bl = models.CharField("N° du bon de livraison", max_length=100, blank=True)
    dossier_depense = models.ForeignKey("expenses.DossierDepense", on_delete=models.SET_NULL, null=True, blank=True, related_name="bons_entree")
    marche = models.ForeignKey("procurement.Marche", on_delete=models.SET_NULL, null=True, blank=True, related_name="bons_entree")
    observation = models.CharField(max_length=255, blank=True)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="BROUILLON")
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    valide_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_le = models.DateTimeField(null=True, blank=True)
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_entree", "-id"]


class LigneBonEntree(models.Model):
    bon = models.ForeignKey(BonEntree, on_delete=models.CASCADE, related_name="lignes")
    article = models.ForeignKey(ArticleStock, on_delete=models.PROTECT, related_name="+")
    quantite = models.DecimalField(max_digits=14, decimal_places=3)
    cout_unitaire = models.DecimalField(max_digits=14, decimal_places=4)
    numero_lot = models.CharField(max_length=100, blank=True)
    date_peremption = models.DateField(null=True, blank=True)


class DemandeAppro(models.Model):
    TYPES = [("INTERNE", "Sortie de stock"), ("ACHAT", "Réapprovisionnement (achat)")]
    STATUT_CHOICES = [("BROUILLON", "Brouillon"), ("SOUMISE", "Soumise"), ("VALIDEE", "Validée"), ("SERVIE", "Servie"), ("TRANSFORMEE", "Transformée en dépense"), ("REJETEE", "Rejetée"), ("ANNULEE", "Annulée")]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    type_demande = models.CharField(max_length=8, choices=TYPES, default="INTERNE")
    magasin = models.ForeignKey(Magasin, on_delete=models.PROTECT, related_name="demandes")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="demandes_appro")
    service = models.ForeignKey("core.Service", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    objet = models.CharField(max_length=255)
    urgence = models.BooleanField(default=False)
    date_souhaitee = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=12, choices=STATUT_CHOICES, default="BROUILLON")
    motif_decision = models.CharField(max_length=255, blank=True)
    demandeur = models.ForeignKey(User, on_delete=models.PROTECT, related_name="demandes_appro")
    decide_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    decide_le = models.DateTimeField(null=True, blank=True)
    dossier_depense = models.ForeignKey("expenses.DossierDepense", on_delete=models.SET_NULL, null=True, blank=True, related_name="demandes_appro")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-cree_le"]


class LigneDemandeAppro(models.Model):
    demande = models.ForeignKey(DemandeAppro, on_delete=models.CASCADE, related_name="lignes")
    article = models.ForeignKey(ArticleStock, on_delete=models.PROTECT, related_name="+")
    quantite = models.DecimalField(max_digits=14, decimal_places=3)
    quantite_accordee = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True)


class BonSortie(models.Model):
    MOTIFS = [("CONSOMMATION", "Consommation du service"), ("REBUT", "Mise au rebut (périmé, cassé)")]
    STATUT_CHOICES = [("BROUILLON", "Brouillon"), ("VALIDE", "Validé"), ("ANNULE", "Annulé")]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    magasin = models.ForeignKey(Magasin, on_delete=models.PROTECT, related_name="bons_sortie")
    date_sortie = models.DateField()
    motif = models.CharField(max_length=12, choices=MOTIFS, default="CONSOMMATION")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, null=True, blank=True, related_name="bons_sortie")
    service = models.ForeignKey("core.Service", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    beneficiaire = models.CharField(max_length=150, blank=True)
    demande = models.ForeignKey(DemandeAppro, on_delete=models.SET_NULL, null=True, blank=True, related_name="bons_sortie")
    observation = models.CharField(max_length=255, blank=True)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="BROUILLON")
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    valide_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_le = models.DateTimeField(null=True, blank=True)
    valeur_totale = models.DecimalField(max_digits=16, decimal_places=2, default=D0)
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_sortie", "-id"]


class LigneBonSortie(models.Model):
    bon = models.ForeignKey(BonSortie, on_delete=models.CASCADE, related_name="lignes")
    article = models.ForeignKey(ArticleStock, on_delete=models.PROTECT, related_name="+")
    quantite = models.DecimalField(max_digits=14, decimal_places=3)
    valeur = models.DecimalField(max_digits=16, decimal_places=2, default=D0)


class BonTransfert(models.Model):
    STATUT_CHOICES = [("BROUILLON", "Brouillon"), ("EXPEDIE", "Expédié"), ("RECU", "Reçu"), ("ANNULE", "Annulé")]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    magasin_source = models.ForeignKey(Magasin, on_delete=models.PROTECT, related_name="transferts_sortants")
    magasin_destination = models.ForeignKey(Magasin, on_delete=models.PROTECT, related_name="transferts_entrants")
    date_transfert = models.DateField()
    observation = models.CharField(max_length=255, blank=True)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="BROUILLON")
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    expedie_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    recu_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_transfert", "-id"]


class LigneBonTransfert(models.Model):
    bon = models.ForeignKey(BonTransfert, on_delete=models.CASCADE, related_name="lignes")
    article = models.ForeignKey(ArticleStock, on_delete=models.PROTECT, related_name="+")
    quantite = models.DecimalField(max_digits=14, decimal_places=3)
    valeur = models.DecimalField(max_digits=16, decimal_places=2, default=D0)
    details_lots = models.JSONField(default=list, blank=True, help_text="Lots prélevés à l'expédition : [{numero_lot, date_peremption, quantite, cout_unitaire}]")


class InventaireMagasin(models.Model):
    STATUT_CHOICES = [("OUVERT", "En cours"), ("CLOS", "Clos"), ("AJUSTE", "Ajusté")]

    libelle = models.CharField(max_length=200)
    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    magasin = models.ForeignKey(Magasin, on_delete=models.PROTECT, related_name="inventaires")
    date_inventaire = models.DateField()
    statut = models.CharField(max_length=8, choices=STATUT_CHOICES, default="OUVERT")
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    ajuste_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["-date_inventaire", "-id"]


class LigneInventaireMagasin(models.Model):
    inventaire = models.ForeignKey(InventaireMagasin, on_delete=models.CASCADE, related_name="lignes")
    article = models.ForeignKey(ArticleStock, on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey(LotStock, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    quantite_theorique = models.DecimalField(max_digits=14, decimal_places=3)
    quantite_comptee = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True)
    cout_unitaire = models.DecimalField(max_digits=14, decimal_places=4, default=D0)
    commentaire = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["article__designation", "lot__date_peremption"]

    @property
    def ecart(self):
        return None if self.quantite_comptee is None else self.quantite_comptee - self.quantite_theorique
