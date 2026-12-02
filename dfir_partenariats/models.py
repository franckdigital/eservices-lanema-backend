"""Lot 7 DFIR - Partenariats et coopération : répertoire des partenaires, conventions (circuit DFIR_CONVENTION, signature,
échéances, renouvellement), engagements, collaborations et évaluation des partenariats."""
from django.conf import settings
from django.db import models


class Partenaire(models.Model):
    nom = models.CharField(max_length=255)
    sigle = models.CharField(max_length=50, blank=True)
    categorie = models.ForeignKey("dfir_socle.Referentiel", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                  limit_choices_to={"type_referentiel": "CATEGORIE_PARTENAIRE"})
    pays = models.CharField(max_length=100, default="Côte d'Ivoire")
    ville = models.CharField(max_length=100, blank=True)
    adresse = models.CharField(max_length=255, blank=True)
    site_web = models.URLField(blank=True)
    email = models.EmailField(blank=True)
    telephone = models.CharField(max_length=40, blank=True)
    description = models.TextField(blank=True)
    domaines = models.ManyToManyField("dfir_socle.Referentiel", blank=True, related_name="+")
    tiers = models.ForeignKey("referentiels.Tiers", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    partenaire_financier = models.ForeignKey("analytique.PartenaireFinancier", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                             help_text="Bailleur ou partenaire financier suivi par l'analytique DAAF")
    actif = models.BooleanField(default=True)
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nom"]

    def __str__(self) -> str:  # pragma: no cover
        return self.sigle or self.nom


class ContactPartenaire(models.Model):
    partenaire = models.ForeignKey(Partenaire, on_delete=models.CASCADE, related_name="contacts")
    nom = models.CharField(max_length=255)
    fonction = models.CharField(max_length=255, blank=True)
    email = models.EmailField(blank=True)
    telephone = models.CharField(max_length=40, blank=True)
    principal = models.BooleanField(default=False)

    class Meta:
        ordering = ["-principal", "nom"]


class ConventionPartenariat(models.Model):
    TYPES = [("CADRE", "Convention-cadre"), ("SPECIFIQUE", "Convention spécifique"), ("PROTOCOLE", "Protocole d'accord"), ("CONTRAT_RECHERCHE", "Contrat de recherche"),
             ("ACCORD_CONFIDENTIALITE", "Accord de confidentialité")]
    STATUTS = [("PROJET", "En préparation"), ("EN_VALIDATION", "En validation"), ("A_SIGNER", "Validée, à signer"), ("EN_VIGUEUR", "En vigueur"),
               ("EXPIREE", "Expirée"), ("RENOUVELEE", "Renouvelée"), ("RESILIEE", "Résiliée"), ("REJETEE", "Rejetée")]

    numero = models.CharField(max_length=30, unique=True)
    partenaire = models.ForeignKey(Partenaire, on_delete=models.PROTECT, related_name="conventions")
    type_convention = models.CharField(max_length=25, choices=TYPES, default="CADRE")
    objet = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    signataire_lanema = models.CharField(max_length=255, blank=True)
    signataire_partenaire = models.CharField(max_length=255, blank=True)
    date_signature = models.DateField(null=True, blank=True)
    date_effet = models.DateField(null=True, blank=True)
    date_echeance = models.DateField(null=True, blank=True, help_text="Vide = durée indéterminée")
    reconduction_tacite = models.BooleanField(default=False)
    preavis_jours = models.PositiveIntegerField(default=90, help_text="Délai de dénonciation avant l'échéance (jours) : alerte à cette date")
    montant = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True, help_text="Engagement financier éventuel (suivi par la DAAF)")
    document = models.FileField(upload_to="dfir/conventions/%Y/", null=True, blank=True)
    statut = models.CharField(max_length=15, choices=STATUTS, default="PROJET")
    convention_precedente = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="renouvellements")
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    motif = models.TextField(blank=True)
    alerte_envoyee_le = models.DateField(null=True, blank=True)
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class EngagementConvention(models.Model):
    PARTIES = [("LANEMA", "LANEMA"), ("PARTENAIRE", "Partenaire")]
    STATUTS = [("A_TENIR", "À tenir"), ("TENU", "Tenu"), ("PARTIEL", "Partiellement tenu"), ("NON_TENU", "Non tenu")]

    convention = models.ForeignKey(ConventionPartenariat, on_delete=models.CASCADE, related_name="engagements")
    partie = models.CharField(max_length=10, choices=PARTIES, default="LANEMA")
    description = models.CharField(max_length=255)
    echeance = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=10, choices=STATUTS, default="A_TENIR")
    commentaire = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["echeance", "id"]


class Collaboration(models.Model):
    TYPES = [("PROJET_CONJOINT", "Projet conjoint"), ("FORMATION_COMMUNE", "Formation commune"), ("MISSION", "Mission conjointe"), ("ECHANGE_EXPERTS", "Échange d'experts"),
             ("PUBLICATION", "Publication commune"), ("ATELIER", "Atelier ou séminaire"), ("CONFERENCE", "Conférence"), ("AUTRE", "Autre")]
    STATUTS = [("PREVUE", "Prévue"), ("EN_COURS", "En cours"), ("REALISEE", "Réalisée"), ("ANNULEE", "Annulée")]

    partenaires = models.ManyToManyField(Partenaire, related_name="collaborations")
    convention = models.ForeignKey(ConventionPartenariat, on_delete=models.SET_NULL, null=True, blank=True, related_name="collaborations")
    type_collaboration = models.CharField(max_length=20, choices=TYPES, default="PROJET_CONJOINT")
    intitule = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    date_debut = models.DateField()
    date_fin = models.DateField(null=True, blank=True)
    lieu = models.CharField(max_length=255, blank=True)
    statut = models.CharField(max_length=10, choices=STATUTS, default="PREVUE")
    resultats = models.TextField(blank=True)
    participants_lanema = models.ManyToManyField("dfir_formateurs.FormateurDFIR", blank=True, related_name="collaborations")
    # liens vers les objets des autres lots
    projet_recherche = models.ForeignKey("dfir_recherche.ProjetRecherche", on_delete=models.SET_NULL, null=True, blank=True, related_name="collaborations")
    projet_innovation = models.ForeignKey("dfir_innovation.ProjetInnovation", on_delete=models.SET_NULL, null=True, blank=True, related_name="collaborations")
    session = models.ForeignKey("dfir_formations.SessionFormation", on_delete=models.SET_NULL, null=True, blank=True, related_name="collaborations")
    mission = models.ForeignKey("dfir_assistance.MissionAssistance", on_delete=models.SET_NULL, null=True, blank=True, related_name="collaborations")
    publication = models.ForeignKey("dfir_recherche.PublicationScientifique", on_delete=models.SET_NULL, null=True, blank=True, related_name="collaborations")
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_debut"]


class EvaluationPartenariat(models.Model):
    RECOMMANDATIONS = [("RENFORCER", "Renforcer"), ("POURSUIVRE", "Poursuivre"), ("REVOIR", "Revoir les modalités"), ("ARRETER", "Arrêter")]

    partenaire = models.ForeignKey(Partenaire, on_delete=models.CASCADE, related_name="evaluations")
    convention = models.ForeignKey(ConventionPartenariat, on_delete=models.SET_NULL, null=True, blank=True, related_name="evaluations")
    annee = models.PositiveIntegerField()
    respect_engagements = models.PositiveSmallIntegerField()
    qualite_collaboration = models.PositiveSmallIntegerField()
    apports = models.PositiveSmallIntegerField(help_text="Apports scientifiques, techniques ou financiers")
    visibilite = models.PositiveSmallIntegerField(help_text="Visibilité et rayonnement pour le LANEMA")
    impact = models.TextField(blank=True, help_text="Résultats concrets obtenus grâce au partenariat")
    recommandation = models.CharField(max_length=10, choices=RECOMMANDATIONS, default="POURSUIVRE")
    commentaire = models.TextField(blank=True)
    evaluateur = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-annee", "-created_at"]
        constraints = [models.UniqueConstraint(fields=["partenaire", "annee", "evaluateur"], name="uniq_evaluation_partenaire_annee")]

    @property
    def score(self):
        return round((self.respect_engagements + self.qualite_collaboration + self.apports + self.visibilite) / 4, 2)
