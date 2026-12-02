from django.conf import settings
from django.db import models

from dfir_participants.models import EntrepriseDFIR


class ProjetRecherche(models.Model):
    TYPE_CHOICES = [
        ("ETUDE_TECHNIQUE", "Étude technique"),
        ("ETUDE_ENTREPRISE", "Étude pour entreprise"),
        ("RECHERCHE", "Recherche"),
    ]
    STATUT_CHOICES = [
        ("PROPOSE", "Proposé"),
        ("EN_VALIDATION", "En validation"),
        ("REJETE", "Rejeté"),
        ("EN_COURS", "En cours"),
        ("ACHEVE", "Achevé"),
        ("ABANDONNE", "Abandonné"),
    ]
    DIFFUSIONS = [("CONFIDENTIELLE", "Confidentielle (demandeur seulement)"), ("INTERNE", "Interne au LANEMA"), ("PARTENAIRES", "Partenaires du projet"),
                  ("PUBLIQUE", "Publique")]

    reference = models.CharField(max_length=50, unique=True)
    titre = models.CharField(max_length=255)
    type_projet = models.CharField(max_length=20, choices=TYPE_CHOICES, default="ETUDE_TECHNIQUE")
    entreprise = models.ForeignKey(
        EntrepriseDFIR, on_delete=models.SET_NULL, null=True, blank=True, related_name="projets_recherche"
    )
    date_debut = models.DateTimeField(auto_now_add=True)
    date_fin_prevue = models.DateField(null=True, blank=True)
    date_fin_reelle = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default="EN_COURS")
    # Lot 4 DFIR
    problematique = models.TextField(blank=True)
    objectifs = models.TextField(blank=True)
    methodologie = models.TextField(blank=True)
    domaine = models.ForeignKey("dfir_socle.Referentiel", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    responsable = models.ForeignKey("dfir_formateurs.FormateurDFIR", on_delete=models.SET_NULL, null=True, blank=True, related_name="projets_responsable",
                                    help_text="Responsable scientifique (répertoire des intervenants)")
    partenaires = models.TextField(blank=True, help_text="Partenaires scientifiques (répertoire des partenaires au Lot 7)")
    demandeur_direction = models.ForeignKey("core.Direction", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                            help_text="Étude demandée par une direction du LANEMA")
    besoin = models.TextField(blank=True, help_text="Besoin exprimé par le demandeur (études)")
    date_debut_prevue = models.DateField(null=True, blank=True)
    budget_previsionnel = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    projet_finance = models.ForeignKey("analytique.ProjetFinance", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                       help_text="Projet financé de l'analytique DAAF : budget, conventions, dépenses réelles")
    resultats = models.TextField(blank=True)
    resultats_exploitables = models.TextField(blank=True)
    applications = models.TextField(blank=True)
    diffusion = models.CharField(max_length=15, choices=DIFFUSIONS, default="INTERNE")
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    motif = models.TextField(blank=True)
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["-date_debut"]

    def __str__(self) -> str:  # pragma: no cover
        return self.titre

    @property
    def est_etude(self):
        return self.type_projet in ("ETUDE_TECHNIQUE", "ETUDE_ENTREPRISE")


class EtapeProjet(models.Model):
    """Étape du planning (ou jalon) : soumise par l'équipe, validée par le service Recherche."""

    STATUTS = [("A_FAIRE", "À faire"), ("EN_COURS", "En cours"), ("SOUMISE", "Soumise à validation"), ("VALIDEE", "Validée"), ("A_REPRENDRE", "À reprendre")]

    projet = models.ForeignKey(ProjetRecherche, on_delete=models.CASCADE, related_name="etapes")
    ordre = models.PositiveIntegerField(default=1)
    intitule = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    jalon = models.BooleanField(default=False)
    livrable = models.CharField(max_length=255, blank=True)
    date_debut = models.DateField(null=True, blank=True)
    date_fin_prevue = models.DateField()
    date_fin_reelle = models.DateField(null=True, blank=True)
    avancement = models.PositiveSmallIntegerField(default=0)
    statut = models.CharField(max_length=12, choices=STATUTS, default="A_FAIRE")
    soumise_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    validee_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    validee_le = models.DateTimeField(null=True, blank=True)
    commentaire = models.TextField(blank=True)

    class Meta:
        ordering = ["projet", "ordre", "date_fin_prevue"]


class VersionRapport(models.Model):
    rapport = models.ForeignKey("RapportRecherche", on_delete=models.CASCADE, related_name="versions")
    numero = models.PositiveIntegerField()
    fichier = models.FileField(upload_to="dfir/rapports/%Y/")
    commentaire = models.CharField(max_length=255, blank=True)
    depose_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-numero"]
        constraints = [models.UniqueConstraint(fields=["rapport", "numero"], name="uniq_version_rapport_dfir")]


class PublicationScientifique(models.Model):
    projet = models.ForeignKey(
        ProjetRecherche, on_delete=models.SET_NULL, null=True, blank=True, related_name="publications"
    )
    titre = models.CharField(max_length=255)
    date_publication = models.DateField(null=True, blank=True)
    # Lot 4 DFIR (les publications existantes sont considérées publiées)
    TYPES = [("ARTICLE", "Article de revue"), ("COMMUNICATION", "Communication"), ("POSTER", "Poster"), ("OUVRAGE", "Ouvrage"), ("CHAPITRE", "Chapitre d'ouvrage"),
             ("RAPPORT_TECHNIQUE", "Rapport technique")]
    STATUTS = [("EN_REDACTION", "En rédaction"), ("SOUMISE", "Soumise"), ("ACCEPTEE", "Acceptée"), ("PUBLIEE", "Publiée"), ("REFUSEE", "Refusée")]
    type_publication = models.CharField(max_length=20, choices=TYPES, default="ARTICLE")
    auteurs = models.TextField(blank=True, help_text="Auteurs dans l'ordre de signature")
    support = models.CharField(max_length=255, blank=True, help_text="Revue, conférence, éditeur")
    references = models.CharField(max_length=255, blank=True, help_text="Volume, numéro, pages")
    doi = models.CharField(max_length=120, blank=True)
    url = models.URLField(blank=True)
    statut = models.CharField(max_length=15, choices=STATUTS, default="PUBLIEE")
    date_soumission = models.DateField(null=True, blank=True)
    document = models.FileField(upload_to="dfir/publications/%Y/", null=True, blank=True)

    class Meta:
        ordering = ["-date_publication"]

    def __str__(self) -> str:  # pragma: no cover
        return self.titre


class RapportRecherche(models.Model):
    projet = models.ForeignKey(ProjetRecherche, on_delete=models.CASCADE, related_name="rapports")
    titre = models.CharField(max_length=255)
    date_creation = models.DateField(auto_now_add=True)
    valide = models.BooleanField(default=False)
    date_validation = models.DateField(null=True, blank=True)
    # Lot 4 DFIR
    TYPES = [("INTERMEDIAIRE", "Rapport intermédiaire"), ("FINAL", "Rapport final")]
    STATUTS = [("BROUILLON", "En rédaction"), ("EN_VALIDATION", "En validation"), ("VALIDE", "Validé"), ("A_REPRENDRE", "À reprendre")]
    type_rapport = models.CharField(max_length=15, choices=TYPES, default="INTERMEDIAIRE")
    statut = models.CharField(max_length=15, choices=STATUTS, default="BROUILLON")
    resume = models.TextField(blank=True)
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    motif = models.TextField(blank=True)

    class Meta:
        ordering = ["-date_creation"]

    def __str__(self) -> str:  # pragma: no cover
        return self.titre


class RecommandationRecherche(models.Model):
    rapport = models.ForeignKey(RapportRecherche, on_delete=models.CASCADE, related_name="recommandations")
    description = models.TextField()
    appliquee = models.BooleanField(default=False)
    # Lot 4 DFIR : valorisation
    destinataire = models.CharField(max_length=255, blank=True, help_text="Entité concernée par la recommandation")
    date_application = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-id"]

    def __str__(self) -> str:  # pragma: no cover
        return f"Recommandation - {self.rapport.titre}"


class CollaborationRecherche(models.Model):
    TYPE_CHOICES = [
        ("UNIVERSITE", "Université"),
        ("CENTRE_RECHERCHE", "Centre de recherche"),
        ("AUTRE", "Autre"),
    ]

    nom_partenaire = models.CharField(max_length=255)
    type_partenaire = models.CharField(max_length=20, choices=TYPE_CHOICES, default="UNIVERSITE")
    date_debut = models.DateField()

    class Meta:
        ordering = ["-date_debut"]

    def __str__(self) -> str:  # pragma: no cover
        return self.nom_partenaire
