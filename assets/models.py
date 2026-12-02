"""Lot 8 - Immobilisations et patrimoine.

Registre unique des immobilisations (numéro d'inventaire, QR code), catégories reliées au plan comptable, localisations, affectations et mouvements,
maintenances, amortissements et dépréciations, inventaires physiques, réformes et sorties validées, états patrimoniaux.
L'ancien registre `dg_patrimoine.Bien` est conservé : une immobilisation peut y être rattachée (`bien_source`).
"""
import secrets
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models


class CategorieImmobilisation(models.Model):
    code = models.CharField(max_length=12, unique=True)
    libelle = models.CharField(max_length=150)
    prefixe = models.CharField("Préfixe du n° d'inventaire", max_length=6)
    compte_immobilisation = models.ForeignKey("comptabilite_ecritures.CompteComptable", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    compte_amortissement = models.ForeignKey("comptabilite_ecritures.CompteComptable", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    compte_dotation = models.ForeignKey("comptabilite_ecritures.CompteComptable", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    amortissable = models.BooleanField(default=True, help_text="Les terrains ne s'amortissent pas")
    duree_ans = models.PositiveIntegerField(null=True, blank=True, help_text="Durée d'amortissement par défaut (à confirmer avec l'Agent comptable)")
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):  # pragma: no cover
        return f"{self.code} {self.libelle}"


class Localisation(models.Model):
    TYPE_CHOICES = [("SITE", "Site"), ("BATIMENT", "Bâtiment"), ("ETAGE", "Étage"), ("SALLE", "Salle ou laboratoire"), ("BUREAU", "Bureau"), ("AUTRE", "Autre")]

    code = models.CharField(max_length=30, unique=True)
    libelle = models.CharField(max_length=150)
    type_localisation = models.CharField(max_length=10, choices=TYPE_CHOICES, default="SALLE")
    parent = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="enfants")
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def chemin(self):
        parts, n = [], self
        while n is not None and len(parts) < 6:
            parts.append(n.libelle)
            n = n.parent
        return " > ".join(reversed(parts))

    def __str__(self):  # pragma: no cover
        return self.chemin()


def _jeton():
    return secrets.token_urlsafe(9)


class Immobilisation(models.Model):
    STATUT_CHOICES = [
        ("EN_SERVICE", "En service"), ("EN_MAINTENANCE", "En maintenance"), ("REFORME", "Réformé"), ("CEDE", "Cédé"), ("PERDU", "Perdu ou volé"), ("DETRUIT", "Détruit"),
    ]
    ACTIFS = ("EN_SERVICE", "EN_MAINTENANCE")

    numero = models.CharField("N° d'inventaire", max_length=30, unique=True, blank=True, null=True)
    qr_jeton = models.CharField(max_length=20, unique=True, default=_jeton, editable=False)
    designation = models.CharField(max_length=255)
    categorie = models.ForeignKey(CategorieImmobilisation, on_delete=models.PROTECT, related_name="immobilisations")
    description = models.TextField(blank=True)
    marque = models.CharField(max_length=100, blank=True)
    modele = models.CharField(max_length=100, blank=True)
    numero_serie = models.CharField(max_length=100, blank=True)
    statut = models.CharField(max_length=15, choices=STATUT_CHOICES, default="EN_SERVICE")

    date_acquisition = models.DateField()
    date_mise_en_service = models.DateField()
    valeur_acquisition = models.DecimalField(max_digits=16, decimal_places=2)
    valeur_residuelle = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0"))
    duree_ans = models.PositiveIntegerField(null=True, blank=True)
    fournisseur = models.ForeignKey("referentiels.Tiers", on_delete=models.SET_NULL, null=True, blank=True, related_name="immobilisations")
    marche = models.ForeignKey("procurement.Marche", on_delete=models.SET_NULL, null=True, blank=True, related_name="immobilisations")
    dossier_depense = models.ForeignKey("expenses.DossierDepense", on_delete=models.SET_NULL, null=True, blank=True, related_name="immobilisations")
    bien_source = models.OneToOneField("dg_patrimoine.Bien", on_delete=models.SET_NULL, null=True, blank=True, related_name="immobilisation")
    exercice_acquisition = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, null=True, blank=True, related_name="immobilisations")

    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, null=True, blank=True, related_name="immobilisations")
    service = models.ForeignKey("core.Service", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    localisation = models.ForeignKey(Localisation, on_delete=models.SET_NULL, null=True, blank=True, related_name="immobilisations")
    responsable = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="immobilisations_confiees")

    garantie_fin = models.DateField(null=True, blank=True)
    garantie_conditions = models.CharField(max_length=255, blank=True)

    date_sortie = models.DateField(null=True, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["numero"]

    def __str__(self):  # pragma: no cover
        return f"{self.numero} {self.designation}"

    @property
    def actif(self):
        return self.statut in self.ACTIFS


class Mouvement(models.Model):
    TYPE_CHOICES = [("ACQUISITION", "Acquisition"), ("AFFECTATION", "Affectation"), ("TRANSFERT", "Transfert"), ("RESTITUTION", "Restitution"), ("SORTIE", "Sortie du patrimoine")]

    immobilisation = models.ForeignKey(Immobilisation, on_delete=models.CASCADE, related_name="mouvements")
    type_mouvement = models.CharField(max_length=12, choices=TYPE_CHOICES)
    date_mouvement = models.DateField()
    direction = models.ForeignKey("core.Direction", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    localisation = models.ForeignKey(Localisation, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    responsable = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    depuis = models.CharField(max_length=255, blank=True)
    motif = models.CharField(max_length=255, blank=True)
    par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_mouvement", "-id"]


class Maintenance(models.Model):
    TYPE_CHOICES = [("PREVENTIVE", "Préventive"), ("CORRECTIVE", "Corrective")]
    STATUT_CHOICES = [("PLANIFIEE", "Planifiée"), ("EN_COURS", "En cours"), ("TERMINEE", "Terminée"), ("ANNULEE", "Annulée")]

    immobilisation = models.ForeignKey(Immobilisation, on_delete=models.CASCADE, related_name="maintenances")
    type_maintenance = models.CharField(max_length=12, choices=TYPE_CHOICES, default="PREVENTIVE")
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="PLANIFIEE")
    date_prevue = models.DateField()
    date_debut = models.DateField(null=True, blank=True)
    date_fin = models.DateField(null=True, blank=True)
    prestataire = models.ForeignKey("referentiels.Tiers", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    description = models.CharField(max_length=255)
    cout = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    periodicite_jours = models.PositiveIntegerField(null=True, blank=True, help_text="Prochaine maintenance préventive planifiée à la clôture")
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["date_prevue", "id"]


class LigneAmortissement(models.Model):
    STATUT_CHOICES = [("CALCULE", "Calculé"), ("COMPTABILISE", "Comptabilisé")]

    immobilisation = models.ForeignKey(Immobilisation, on_delete=models.CASCADE, related_name="amortissements")
    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="amortissements")
    dotation = models.DecimalField(max_digits=16, decimal_places=2)
    cumul = models.DecimalField(max_digits=16, decimal_places=2)
    vnc = models.DecimalField(max_digits=16, decimal_places=2)
    statut = models.CharField(max_length=12, choices=STATUT_CHOICES, default="CALCULE")
    ecriture = models.ForeignKey("public_accounting.Ecriture", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["exercice__date_debut"]
        constraints = [models.UniqueConstraint(fields=["immobilisation", "exercice"], name="uniq_amortissement_par_exercice")]


class Depreciation(models.Model):
    immobilisation = models.ForeignKey(Immobilisation, on_delete=models.CASCADE, related_name="depreciations")
    date_constat = models.DateField()
    montant = models.DecimalField(max_digits=16, decimal_places=2, help_text="Positif : dépréciation ; négatif : reprise")
    motif = models.CharField(max_length=255)
    constate_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-date_constat", "-id"]


class SortiePatrimoine(models.Model):
    TYPE_CHOICES = [("REFORME", "Réforme (mise au rebut)"), ("CESSION", "Cession"), ("DON", "Don"), ("PERTE", "Perte ou vol"), ("DESTRUCTION", "Destruction")]
    STATUT_CHOICES = [("DEMANDEE", "En validation"), ("APPROUVEE", "Approuvée"), ("REJETEE", "Rejetée"), ("COMPTABILISEE", "Comptabilisée")]
    STATUT_FINAL = {"REFORME": "REFORME", "CESSION": "CEDE", "DON": "CEDE", "PERTE": "PERDU", "DESTRUCTION": "DETRUIT"}

    immobilisation = models.ForeignKey(Immobilisation, on_delete=models.PROTECT, related_name="sorties")
    type_sortie = models.CharField(max_length=12, choices=TYPE_CHOICES)
    date_sortie = models.DateField()
    motif = models.TextField()
    valeur_cession = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0"))
    acquereur = models.CharField(max_length=200, blank=True)
    statut = models.CharField(max_length=14, choices=STATUT_CHOICES, default="DEMANDEE")
    vnc_sortie = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    ecriture = models.ForeignKey("public_accounting.Ecriture", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    demande_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-cree_le"]


class Inventaire(models.Model):
    STATUT_CHOICES = [("OUVERT", "En cours"), ("CLOS", "Clos")]

    libelle = models.CharField(max_length=200)
    date_inventaire = models.DateField()
    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="inventaires_physiques")
    direction = models.ForeignKey("core.Direction", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    localisation = models.ForeignKey(Localisation, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    statut = models.CharField(max_length=6, choices=STATUT_CHOICES, default="OUVERT")
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    clos_le = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-date_inventaire", "-id"]


class LigneInventaire(models.Model):
    CONSTAT_CHOICES = [("A_VERIFIER", "À vérifier"), ("PRESENT", "Présent"), ("DEPLACE", "Présent, localisation différente"), ("ABSENT", "Introuvable"), ("ENDOMMAGE", "Présent, endommagé")]

    inventaire = models.ForeignKey(Inventaire, on_delete=models.CASCADE, related_name="lignes")
    immobilisation = models.ForeignKey(Immobilisation, on_delete=models.PROTECT, related_name="lignes_inventaire")
    constat = models.CharField(max_length=10, choices=CONSTAT_CHOICES, default="A_VERIFIER")
    localisation_constatee = models.ForeignKey(Localisation, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    observation = models.CharField(max_length=255, blank=True)
    verifie_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    verifie_le = models.DateTimeField(null=True, blank=True)
    regularise = models.BooleanField(default=False)

    class Meta:
        ordering = ["immobilisation__numero"]
        constraints = [models.UniqueConstraint(fields=["inventaire", "immobilisation"], name="uniq_ligne_inventaire")]


class PieceImmobilisation(models.Model):
    TYPE_CHOICES = [("FACTURE", "Facture"), ("PHOTO", "Photo"), ("GARANTIE", "Certificat de garantie"), ("NOTICE", "Notice"), ("PV", "Procès-verbal"), ("AUTRE", "Autre")]

    immobilisation = models.ForeignKey(Immobilisation, on_delete=models.CASCADE, related_name="pieces")
    type_piece = models.CharField(max_length=10, choices=TYPE_CHOICES, default="AUTRE")
    libelle = models.CharField(max_length=200)
    fichier = models.FileField(upload_to="patrimoine/%Y/")
    ajoute_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    ajoute_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-ajoute_le"]
