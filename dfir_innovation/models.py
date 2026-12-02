from django.conf import settings
from django.db import models


class ProjetInnovation(models.Model):
    STATUT_CHOICES = [
        ("EN_COURS", "En cours"),
        ("ACHEVE", "Achevé"),
        ("ABANDONNE", "Abandonné"),
    ]

    reference = models.CharField(max_length=50, unique=True)
    titre = models.CharField(max_length=255)
    date_lancement = models.DateTimeField(auto_now_add=True)
    date_fin_prevue = models.DateField(null=True, blank=True)
    date_fin_reelle = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default="EN_COURS")
    methode_developpee = models.BooleanField(default=False)
    prototype_realise = models.BooleanField(default=False)
    mis_en_oeuvre = models.BooleanField(default=False)
    partenariat = models.BooleanField(default=False)
    # Lot 5 DFIR
    idee = models.ForeignKey("IdeeInnovation", on_delete=models.SET_NULL, null=True, blank=True, related_name="projets")
    description = models.TextField(blank=True)
    objectifs = models.TextField(blank=True)
    responsable = models.ForeignKey("dfir_formateurs.FormateurDFIR", on_delete=models.SET_NULL, null=True, blank=True, related_name="projets_innovation")
    budget_previsionnel = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    projet_finance = models.ForeignKey("analytique.ProjetFinance", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    partenaires = models.TextField(blank=True)
    mise_en_oeuvre = models.TextField(blank=True, help_text="Où et comment l'innovation est mise en œuvre")
    date_mise_en_oeuvre = models.DateField(null=True, blank=True)
    motif = models.TextField(blank=True)
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["-date_lancement"]

    def __str__(self) -> str:  # pragma: no cover
        return self.titre


class IdeeInnovation(models.Model):
    """Boîte à idées : ouverte à tous les agents du LANEMA."""

    STATUTS = [("EN_EVALUATION", "En évaluation"), ("RETENUE", "Retenue"), ("REJETEE", "Rejetée"), ("PROJET", "Devenue projet")]

    numero = models.CharField(max_length=30, unique=True)
    titre = models.CharField(max_length=255)
    probleme = models.TextField(help_text="Problème constaté ou opportunité")
    description = models.TextField(help_text="Idée proposée")
    benefices = models.TextField(blank=True, help_text="Bénéfices attendus")
    domaine = models.ForeignKey("dfir_socle.Referentiel", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    auteur = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="idees_innovation")
    co_auteurs = models.CharField(max_length=255, blank=True)
    statut = models.CharField(max_length=15, choices=STATUTS, default="EN_EVALUATION")
    motif = models.TextField(blank=True)
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class EvaluationIdee(models.Model):
    """Grille d'évaluation d'une idée (notes de 1 à 5)."""

    CRITERES = [("pertinence", "Pertinence pour le LANEMA"), ("faisabilite", "Faisabilité technique"), ("impact", "Impact attendu"),
                ("cout", "Coût raisonnable"), ("originalite", "Originalité")]

    idee = models.ForeignKey(IdeeInnovation, on_delete=models.CASCADE, related_name="evaluations")
    evaluateur = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    pertinence = models.PositiveSmallIntegerField()
    faisabilite = models.PositiveSmallIntegerField()
    impact = models.PositiveSmallIntegerField()
    cout = models.PositiveSmallIntegerField()
    originalite = models.PositiveSmallIntegerField()
    avis = models.CharField(max_length=12, choices=[("RETENIR", "À retenir"), ("REJETER", "À rejeter"), ("APPROFONDIR", "À approfondir")], default="RETENIR")
    commentaire = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["idee", "evaluateur"], name="uniq_evaluation_idee")]

    @property
    def score(self):
        return round((self.pertinence + self.faisabilite + self.impact + self.cout + self.originalite) / 5, 2)


class EtapeInnovation(models.Model):
    STATUTS = [("A_FAIRE", "À faire"), ("EN_COURS", "En cours"), ("TERMINEE", "Terminée")]

    projet = models.ForeignKey(ProjetInnovation, on_delete=models.CASCADE, related_name="etapes")
    ordre = models.PositiveIntegerField(default=1)
    intitule = models.CharField(max_length=255)
    date_fin_prevue = models.DateField()
    avancement = models.PositiveSmallIntegerField(default=0)
    statut = models.CharField(max_length=10, choices=STATUTS, default="A_FAIRE")

    class Meta:
        ordering = ["projet", "ordre"]


class Prototype(models.Model):
    STATUTS = [("EN_CONCEPTION", "En conception"), ("EN_TEST", "En test"), ("VALIDE", "Validé"), ("ABANDONNE", "Abandonné")]

    projet = models.ForeignKey(ProjetInnovation, on_delete=models.CASCADE, related_name="prototypes")
    nom = models.CharField(max_length=255)
    version = models.PositiveIntegerField(default=1)
    description = models.TextField(blank=True)
    modifications = models.TextField(blank=True, help_text="Changements par rapport à la version précédente")
    document = models.FileField(upload_to="dfir/prototypes/%Y/", null=True, blank=True)
    statut = models.CharField(max_length=15, choices=STATUTS, default="EN_CONCEPTION")
    valide_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["projet", "nom", "-version"]
        constraints = [models.UniqueConstraint(fields=["projet", "nom", "version"], name="uniq_version_prototype")]


class TestPrototype(models.Model):
    prototype = models.ForeignKey(Prototype, on_delete=models.CASCADE, related_name="tests")
    date_test = models.DateField()
    protocole = models.TextField()
    resultats = models.TextField()
    conforme = models.BooleanField()
    realise_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_test"]


class MethodeProcede(models.Model):
    """Méthode ou procédé versionné ; une nouvelle version validée remplace la précédente."""

    TYPES = [("METHODE", "Méthode"), ("PROCEDE", "Procédé")]
    STATUTS = [("BROUILLON", "En rédaction"), ("A_VALIDER", "À valider"), ("VALIDEE", "Validée (en vigueur)"), ("REMPLACEE", "Remplacée"), ("REJETEE", "Rejetée")]

    projet = models.ForeignKey(ProjetInnovation, on_delete=models.SET_NULL, null=True, blank=True, related_name="methodes")
    type_methode = models.CharField(max_length=10, choices=TYPES, default="METHODE")
    code = models.CharField(max_length=30)
    titre = models.CharField(max_length=255)
    version = models.PositiveIntegerField(default=1)
    domaine_application = models.CharField(max_length=255, blank=True)
    contenu = models.TextField(help_text="Principe, mode opératoire, critères d'acceptation")
    document = models.FileField(upload_to="dfir/methodes/%Y/", null=True, blank=True)
    statut = models.CharField(max_length=10, choices=STATUTS, default="BROUILLON")
    redige_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_le = models.DateTimeField(null=True, blank=True)
    motif = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["code", "-version"]
        constraints = [models.UniqueConstraint(fields=["code", "version"], name="uniq_version_methode")]


class ActionTransfert(models.Model):
    """Action de transfert de compétences vers des agents du LANEMA ou des entreprises."""

    STATUTS = [("PLANIFIEE", "Planifiée"), ("EN_COURS", "En cours"), ("TERMINEE", "Terminée"), ("ANNULEE", "Annulée")]
    PUBLICS = [("INTERNE", "Agents du LANEMA"), ("ENTREPRISE", "Entreprise")]

    numero = models.CharField(max_length=30, unique=True)
    intitule = models.CharField(max_length=255)
    objectifs = models.TextField(blank=True)
    public = models.CharField(max_length=10, choices=PUBLICS, default="INTERNE")
    entreprise = models.ForeignKey("dfir_participants.EntrepriseDFIR", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    competences = models.ManyToManyField("dfir_socle.Referentiel", blank=True, related_name="+")
    experts = models.ManyToManyField("dfir_formateurs.FormateurDFIR", blank=True, related_name="transferts")
    projet = models.ForeignKey(ProjetInnovation, on_delete=models.SET_NULL, null=True, blank=True, related_name="transferts")
    methode = models.ForeignKey(MethodeProcede, on_delete=models.SET_NULL, null=True, blank=True, related_name="transferts",
                                help_text="Méthode ou procédé transféré")
    sessions = models.ManyToManyField("dfir_formations.SessionFormation", blank=True, related_name="transferts",
                                      help_text="Sessions de formation support (Gestion des formations)")
    date_debut = models.DateField()
    date_fin = models.DateField()
    nombre_heures = models.DecimalField(max_digits=6, decimal_places=1, default=0)
    statut = models.CharField(max_length=10, choices=STATUTS, default="PLANIFIEE")
    bilan = models.TextField(blank=True)
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_debut"]


class BeneficiaireTransfert(models.Model):
    NIVEAUX = [(1, "Notions"), (2, "Opérationnel"), (3, "Confirmé"), (4, "Expert")]
    APPLICATIONS = [("NON_EVALUEE", "Non évaluée"), ("APPLIQUEE", "Appliquée"), ("PARTIELLE", "Partiellement appliquée"), ("NON_APPLIQUEE", "Non appliquée")]

    action = models.ForeignKey(ActionTransfert, on_delete=models.CASCADE, related_name="beneficiaires")
    nom = models.CharField(max_length=255)
    fonction = models.CharField(max_length=255, blank=True)
    structure = models.CharField(max_length=255, blank=True, help_text="Service ou entreprise")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    niveau_avant = models.PositiveSmallIntegerField(choices=NIVEAUX, null=True, blank=True)
    niveau_apres = models.PositiveSmallIntegerField(choices=NIVEAUX, null=True, blank=True)
    application = models.CharField(max_length=15, choices=APPLICATIONS, default="NON_EVALUEE")
    commentaire_application = models.TextField(blank=True)
    date_evaluation_application = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["nom"]
