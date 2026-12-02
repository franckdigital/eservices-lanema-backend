"""Lot 7 - Marchés publics, achats et fournisseurs.

Chaîne : besoin annuel -> ligne du plan de passation -> marché (procédure, offres, évaluation, attribution)
-> contrat (avenants, garanties) -> exécution (commandes, livraisons, réceptions, pénalités, paiements).
Les paiements sont ceux des dossiers de dépense (Lot 3) rattachés au marché.
"""
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models

NATURES = [("TRAVAUX", "Travaux"), ("FOURNITURES", "Fournitures"), ("SERVICES", "Services"), ("PRESTATIONS_INTELLECTUELLES", "Prestations intellectuelles")]
PROCEDURES = [
    ("AOO", "Appel d'offres ouvert"), ("AOR", "Appel d'offres restreint"), ("DEMANDE_COTATION", "Demande de cotation"),
    ("CONSULTATION", "Consultation restreinte"), ("GRE_A_GRE", "Gré à gré (entente directe)"),
]


class BesoinAnnuel(models.Model):
    """Besoin d'achat exprimé par une direction pour l'exercice."""

    STATUT_CHOICES = [("SOUMIS", "Soumis"), ("RETENU", "Retenu"), ("REJETE", "Rejeté"), ("INTEGRE", "Intégré au plan")]

    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="besoins_achat")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="besoins_achat")
    objet = models.CharField(max_length=255)
    nature = models.CharField(max_length=30, choices=NATURES, default="FOURNITURES")
    description = models.TextField(blank=True)
    quantite = models.CharField(max_length=100, blank=True)
    montant_estime = models.DecimalField(max_digits=16, decimal_places=2)
    justification = models.TextField(blank=True)
    periode_souhaitee = models.CharField(max_length=60, blank=True)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="SOUMIS")
    motif_decision = models.CharField(max_length=255, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-cree_le"]


class LignePlan(models.Model):
    """Ligne du plan de passation des marchés."""

    STATUT_CHOICES = [("PLANIFIE", "Planifié"), ("LANCE", "Lancé"), ("ATTRIBUE", "Attribué"), ("ABANDONNE", "Abandonné")]

    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="lignes_plan")
    besoin = models.ForeignKey(BesoinAnnuel, on_delete=models.SET_NULL, null=True, blank=True, related_name="lignes_plan")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="+")
    objet = models.CharField(max_length=255)
    nature = models.CharField(max_length=30, choices=NATURES, default="FOURNITURES")
    procedure = models.CharField(max_length=20, choices=PROCEDURES, default="DEMANDE_COTATION")
    montant_estime = models.DecimalField(max_digits=16, decimal_places=2)
    ligne_budgetaire = models.ForeignKey("budget.LigneBudgetaire", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    date_lancement_prevue = models.DateField(null=True, blank=True)
    date_attribution_prevue = models.DateField(null=True, blank=True)
    date_fin_prevue = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="PLANIFIE")
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date_lancement_prevue", "id"]


class Marche(models.Model):
    STATUT_CHOICES = [
        ("PREPARATION", "En préparation"), ("LANCE", "Lancé"), ("OFFRES_RECUES", "Offres reçues"), ("EVALUATION", "En évaluation"),
        ("ATTRIBUTION", "Attribution en validation"), ("ATTRIBUE", "Attribué"), ("CONTRACTE", "Contrat signé"), ("EN_EXECUTION", "En exécution"),
        ("RECEPTIONNE", "Réceptionné"), ("CLOTURE", "Clôturé"), ("INFRUCTUEUX", "Infructueux"), ("ANNULE", "Annulé"),
    ]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    exercice = models.ForeignKey("referentiels.ExerciceBudgetaire", on_delete=models.PROTECT, related_name="marches")
    ligne_plan = models.ForeignKey(LignePlan, on_delete=models.SET_NULL, null=True, blank=True, related_name="marches")
    direction = models.ForeignKey("core.Direction", on_delete=models.PROTECT, related_name="marches")
    objet = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    nature = models.CharField(max_length=30, choices=NATURES, default="FOURNITURES")
    procedure = models.CharField(max_length=20, choices=PROCEDURES, default="DEMANDE_COTATION")
    montant_estime = models.DecimalField(max_digits=16, decimal_places=2)
    ligne_budgetaire = models.ForeignKey("budget.LigneBudgetaire", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    statut = models.CharField(max_length=15, choices=STATUT_CHOICES, default="PREPARATION")

    reference_appel = models.CharField(max_length=100, blank=True)
    date_lancement = models.DateField(null=True, blank=True)
    date_limite_offres = models.DateField(null=True, blank=True)
    date_ouverture_plis = models.DateField(null=True, blank=True)
    motif_cloture = models.CharField(max_length=255, blank=True)

    # Attribution
    attributaire = models.ForeignKey("referentiels.Tiers", on_delete=models.PROTECT, null=True, blank=True, related_name="marches_attribues")
    montant_attribue = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    date_attribution = models.DateField(null=True, blank=True)
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-cree_le"]

    def __str__(self):  # pragma: no cover
        return f"{self.numero} {self.objet}"

    @property
    def contrat_actuel(self):
        return getattr(self, "contrat", None)


class Offre(models.Model):
    marche = models.ForeignKey(Marche, on_delete=models.CASCADE, related_name="offres")
    soumissionnaire = models.ForeignKey("referentiels.Tiers", on_delete=models.PROTECT, related_name="offres")
    montant = models.DecimalField(max_digits=16, decimal_places=2)
    delai_jours = models.PositiveIntegerField(null=True, blank=True)
    date_reception = models.DateField()
    recevable = models.BooleanField(default=True)
    motif_rejet = models.CharField(max_length=255, blank=True)
    note_technique = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    note_financiere = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    note_globale = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    rang = models.PositiveIntegerField(null=True, blank=True)
    observation = models.TextField(blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["rang", "montant"]
        constraints = [models.UniqueConstraint(fields=["marche", "soumissionnaire"], name="uniq_offre_par_soumissionnaire")]


class Contrat(models.Model):
    STATUT_CHOICES = [("SIGNE", "Signé"), ("EN_COURS", "En cours"), ("TERMINE", "Terminé"), ("RESILIE", "Résilié")]

    marche = models.OneToOneField(Marche, on_delete=models.PROTECT, related_name="contrat")
    numero = models.CharField(max_length=30, unique=True)
    fournisseur = models.ForeignKey("referentiels.Tiers", on_delete=models.PROTECT, related_name="contrats")
    objet = models.CharField(max_length=255)
    montant_initial = models.DecimalField(max_digits=16, decimal_places=2)
    date_signature = models.DateField()
    date_demarrage = models.DateField(null=True, blank=True)
    delai_execution_jours = models.PositiveIntegerField(null=True, blank=True)
    taux_penalite_jour = models.DecimalField("Pénalité par jour de retard (% du montant)", max_digits=6, decimal_places=3, null=True, blank=True)
    plafond_penalite_pct = models.DecimalField("Plafond des pénalités (% du montant)", max_digits=5, decimal_places=2, null=True, blank=True)
    taux_retenue_garantie = models.DecimalField("Retenue de garantie (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="SIGNE")
    signe_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    resiliation_motif = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-date_signature"]


class Avenant(models.Model):
    STATUT_CHOICES = [("PROPOSE", "Proposé"), ("APPROUVE", "Approuvé"), ("REJETE", "Rejeté")]

    contrat = models.ForeignKey(Contrat, on_delete=models.CASCADE, related_name="avenants")
    numero = models.PositiveIntegerField()
    objet = models.CharField(max_length=255)
    variation_montant = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0"))
    variation_delai_jours = models.IntegerField(default=0)
    date_avenant = models.DateField()
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="PROPOSE")
    propose_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    decide_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    decide_le = models.DateField(null=True, blank=True)
    motif_decision = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["numero"]
        constraints = [models.UniqueConstraint(fields=["contrat", "numero"], name="uniq_avenant_numero")]


class Garantie(models.Model):
    TYPE_CHOICES = [("SOUMISSION", "Garantie de soumission"), ("AVANCE", "Garantie de restitution d'avance"), ("BONNE_EXECUTION", "Garantie de bonne exécution"),
                    ("RETENUE", "Retenue de garantie"), ("DECENNALE", "Garantie décennale"), ("TECHNIQUE", "Garantie technique / constructeur")]
    STATUT_CHOICES = [("ACTIVE", "Active"), ("LIBEREE", "Libérée"), ("ECHUE", "Échue non libérée"), ("APPELEE", "Appelée")]

    contrat = models.ForeignKey(Contrat, on_delete=models.CASCADE, related_name="garanties")
    type_garantie = models.CharField(max_length=20, choices=TYPE_CHOICES)
    montant = models.DecimalField(max_digits=16, decimal_places=2)
    emetteur = models.CharField("Banque ou assureur", max_length=150, blank=True)
    reference = models.CharField(max_length=100, blank=True)
    date_emission = models.DateField(null=True, blank=True)
    date_echeance = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="ACTIVE")
    liberee_le = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["date_echeance"]


class Commande(models.Model):
    STATUT_CHOICES = [("PASSEE", "Passée"), ("PARTIELLE", "Partiellement livrée"), ("LIVREE", "Livrée"), ("ANNULEE", "Annulée")]

    contrat = models.ForeignKey(Contrat, on_delete=models.PROTECT, related_name="commandes")
    reference = models.CharField(max_length=40, unique=True)
    objet = models.CharField(max_length=255)
    montant = models.DecimalField(max_digits=16, decimal_places=2)
    date_commande = models.DateField()
    date_livraison_prevue = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="PASSEE")
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-date_commande", "-id"]


class Livraison(models.Model):
    commande = models.ForeignKey(Commande, on_delete=models.CASCADE, related_name="livraisons")
    date_livraison = models.DateField()
    bon_livraison = models.CharField(max_length=100, blank=True)
    montant = models.DecimalField("Valeur livrée", max_digits=16, decimal_places=2)
    conforme = models.BooleanField(default=True)
    observation = models.CharField(max_length=255, blank=True)
    recu_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-date_livraison", "-id"]


class Reception(models.Model):
    """Procès-verbal de réception des prestations (provisoire puis définitive)."""

    TYPE_CHOICES = [("PROVISOIRE", "Réception provisoire"), ("DEFINITIVE", "Réception définitive")]

    contrat = models.ForeignKey(Contrat, on_delete=models.CASCADE, related_name="receptions")
    type_reception = models.CharField(max_length=12, choices=TYPE_CHOICES)
    date_reception = models.DateField()
    reserves = models.TextField(blank=True)
    conforme = models.BooleanField(default=True)
    pv_numero = models.CharField(max_length=60, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["date_reception", "id"]


class Penalite(models.Model):
    STATUT_CHOICES = [("PROPOSEE", "Proposée"), ("APPLIQUEE", "Appliquée"), ("ANNULEE", "Annulée")]

    contrat = models.ForeignKey(Contrat, on_delete=models.CASCADE, related_name="penalites")
    motif = models.CharField(max_length=255)
    jours_retard = models.PositiveIntegerField(default=0)
    montant = models.DecimalField(max_digits=16, decimal_places=2)
    date_penalite = models.DateField()
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="PROPOSEE")
    decide_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cree_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-date_penalite", "-id"]


class PieceMarche(models.Model):
    TYPE_CHOICES = [("DAO", "Dossier d'appel d'offres"), ("OFFRE", "Offre"), ("PV_EVALUATION", "PV d'évaluation"), ("PV_ATTRIBUTION", "PV d'attribution"),
                    ("CONTRAT", "Contrat signé"), ("AVENANT", "Avenant"), ("PV_RECEPTION", "PV de réception"), ("GARANTIE", "Garantie"), ("AUTRE", "Autre")]

    marche = models.ForeignKey(Marche, on_delete=models.CASCADE, related_name="pieces")
    type_piece = models.CharField(max_length=15, choices=TYPE_CHOICES, default="AUTRE")
    libelle = models.CharField(max_length=200)
    fichier = models.FileField(upload_to="marches/%Y/")
    ajoute_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    ajoute_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-ajoute_le"]


class HistoriqueMarche(models.Model):
    marche = models.ForeignKey(Marche, on_delete=models.CASCADE, related_name="historique")
    etape = models.CharField(max_length=30)
    detail = models.CharField(max_length=500)
    par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    date = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "id"]


class QualificationFournisseur(models.Model):
    """Agrément et conformité d'un fournisseur (extension du Tiers)."""

    STATUT_CHOICES = [("EN_ATTENTE", "En attente"), ("AGREE", "Agréé"), ("SUSPENDU", "Suspendu"), ("LISTE_NOIRE", "Liste noire")]

    tiers = models.OneToOneField("referentiels.Tiers", on_delete=models.CASCADE, related_name="qualification")
    statut = models.CharField(max_length=12, choices=STATUT_CHOICES, default="EN_ATTENTE")
    categories = models.CharField("Domaines d'activité", max_length=255, blank=True)
    date_agrement = models.DateField(null=True, blank=True)
    regularite_fiscale_jusqu = models.DateField(null=True, blank=True)
    regularite_sociale_jusqu = models.DateField(null=True, blank=True)
    registre_commerce_jusqu = models.DateField(null=True, blank=True)
    motif = models.CharField(max_length=255, blank=True)
    mis_a_jour_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    mis_a_jour_le = models.DateTimeField(auto_now=True)


class EvaluationFournisseur(models.Model):
    tiers = models.ForeignKey("referentiels.Tiers", on_delete=models.CASCADE, related_name="evaluations")
    marche = models.ForeignKey(Marche, on_delete=models.SET_NULL, null=True, blank=True, related_name="evaluations_fournisseur")
    note = models.PositiveSmallIntegerField(help_text="Note de 1 à 5")
    delais = models.PositiveSmallIntegerField(null=True, blank=True)
    qualite = models.PositiveSmallIntegerField(null=True, blank=True)
    commentaire = models.CharField(max_length=255, blank=True)
    date = models.DateField()
    evalue_par = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-date", "-id"]
