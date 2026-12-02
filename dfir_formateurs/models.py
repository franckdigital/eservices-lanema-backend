from django.conf import settings
from django.db import models
from django.utils import timezone


class FormateurDFIR(models.Model):
    """Intervenant DFIR (Lot 3) : agent du LANEMA (compte e-services) ou intervenant externe (sans compte)."""

    TYPES = [("INTERNE", "Agent du LANEMA"), ("EXTERNE", "Intervenant externe")]
    CATEGORIES = [("FORMATEUR", "Formateur"), ("EXPERT", "Expert"), ("FORMATEUR_EXPERT", "Formateur et expert")]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True, related_name="formateur_dfir")
    specialite = models.CharField(max_length=255, blank=True)
    date_qualification = models.DateField(null=True, blank=True)
    disponible = models.BooleanField(default=True)
    # Lot 3 DFIR
    type_intervenant = models.CharField(max_length=10, choices=TYPES, default="INTERNE")
    categorie = models.CharField(max_length=20, choices=CATEGORIES, default="FORMATEUR")
    nom = models.CharField(max_length=150, blank=True, help_text="Intervenant externe (pour un agent : nom du compte)")
    prenom = models.CharField(max_length=150, blank=True)
    email = models.EmailField(blank=True)
    telephone = models.CharField(max_length=40, blank=True)
    organisme = models.CharField(max_length=255, blank=True, help_text="Employeur ou structure de l'intervenant externe")
    titre = models.CharField(max_length=255, blank=True, help_text="Fonction, grade ou titre")
    biographie = models.TextField(blank=True)
    domaines = models.ManyToManyField("dfir_socle.Referentiel", blank=True, related_name="+")
    tarif_horaire = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                        help_text="Tarif horaire convenu avec l'intervenant externe (FCFA). Vide = non défini.")
    tiers = models.ForeignKey("referentiels.Tiers", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                              help_text="Fiche fournisseur (référentiel des tiers) pour le paiement des vacations")
    actif = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-date_qualification"]

    def __str__(self) -> str:  # pragma: no cover
        return self.nom_complet

    @property
    def nom_complet(self):
        if self.user_id:
            return self.user.get_full_name() or self.user.username
        return f"{self.prenom} {self.nom}".strip() or f"Intervenant {self.pk}"

    @property
    def email_contact(self):
        return self.email or (self.user.email if self.user_id else "")


class QualificationIntervenant(models.Model):
    TYPES = [("DIPLOME", "Diplôme"), ("CERTIFICATION", "Certification"), ("HABILITATION", "Habilitation"), ("ATTESTATION", "Attestation de formation")]

    intervenant = models.ForeignKey(FormateurDFIR, on_delete=models.CASCADE, related_name="qualifications")
    type_qualification = models.CharField(max_length=15, choices=TYPES, default="DIPLOME")
    intitule = models.CharField(max_length=255)
    organisme = models.CharField(max_length=255, blank=True)
    date_obtention = models.DateField(null=True, blank=True)
    date_expiration = models.DateField(null=True, blank=True)
    piece = models.FileField(upload_to="dfir/intervenants/%Y/", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_obtention", "intitule"]


class ExperienceIntervenant(models.Model):
    intervenant = models.ForeignKey(FormateurDFIR, on_delete=models.CASCADE, related_name="experiences")
    poste = models.CharField(max_length=255)
    organisme = models.CharField(max_length=255, blank=True)
    date_debut = models.DateField(null=True, blank=True)
    date_fin = models.DateField(null=True, blank=True)
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["-date_debut"]


class CompetenceIntervenant(models.Model):
    NIVEAUX = [(1, "Notions"), (2, "Opérationnel"), (3, "Confirmé"), (4, "Expert")]

    intervenant = models.ForeignKey(FormateurDFIR, on_delete=models.CASCADE, related_name="competences")
    competence = models.ForeignKey("dfir_socle.Referentiel", on_delete=models.PROTECT, related_name="+", limit_choices_to={"type_referentiel": "COMPETENCE"})
    niveau = models.PositiveSmallIntegerField(choices=NIVEAUX, default=2)
    commentaire = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-niveau"]
        constraints = [models.UniqueConstraint(fields=["intervenant", "competence"], name="uniq_competence_intervenant")]


class Indisponibilite(models.Model):
    MOTIFS = [("CONGE", "Congé"), ("MISSION", "Mission ou déplacement"), ("FORMATION", "Formation suivie"), ("MALADIE", "Absence maladie"), ("AUTRE", "Autre")]

    intervenant = models.ForeignKey(FormateurDFIR, on_delete=models.CASCADE, related_name="indisponibilites")
    date_debut = models.DateField()
    date_fin = models.DateField()
    motif = models.CharField(max_length=10, choices=MOTIFS, default="AUTRE")
    commentaire = models.CharField(max_length=255, blank=True)
    saisi_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_debut"]


class AffectationIntervenant(models.Model):
    """Affectation à une étude, une mission ou une autre activité (les sessions de formation se gèrent par les séances, Lot 2)."""

    TYPES = [("ETUDE", "Étude technique"), ("MISSION", "Mission d'assistance"), ("RECHERCHE", "Projet de recherche"), ("AUTRE", "Autre activité")]
    ROLES = [("RESPONSABLE", "Responsable"), ("EXPERT", "Expert"), ("MEMBRE", "Membre de l'équipe"), ("APPUI", "Appui ponctuel")]
    STATUTS = [("PREVUE", "Prévue"), ("REALISEE", "Réalisée"), ("ANNULEE", "Annulée")]

    intervenant = models.ForeignKey(FormateurDFIR, on_delete=models.CASCADE, related_name="affectations")
    type_activite = models.CharField(max_length=10, choices=TYPES, default="MISSION")
    libelle = models.CharField(max_length=255)
    reference = models.CharField(max_length=60, blank=True, help_text="Référence du dossier (étude, mission...)")
    role = models.CharField(max_length=12, choices=ROLES, default="EXPERT")
    date_debut = models.DateField()
    date_fin = models.DateField()
    bloquant = models.BooleanField(default=True, help_text="L'intervenant est indisponible pour d'autres activités sur ces dates (ex. mission sur site)")
    heures_prevues = models.DecimalField(max_digits=7, decimal_places=1, default=0)
    heures_realisees = models.DecimalField(max_digits=7, decimal_places=1, null=True, blank=True)
    statut = models.CharField(max_length=10, choices=STATUTS, default="PREVUE")
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    projet_innovation = models.ForeignKey("dfir_innovation.ProjetInnovation", on_delete=models.CASCADE, null=True, blank=True, related_name="equipe",
                                          help_text="Projet d'innovation (Lot 5)")
    projet = models.ForeignKey("dfir_recherche.ProjetRecherche", on_delete=models.CASCADE, null=True, blank=True, related_name="equipe",
                               help_text="Projet de recherche ou étude (Lot 4) : l'affectation est gérée depuis le projet")
    mission = models.ForeignKey("dfir_assistance.MissionAssistance", on_delete=models.CASCADE, null=True, blank=True, related_name="experts",
                                help_text="Mission d'assistance (Lot 6) : l'affectation est gérée depuis la mission")

    class Meta:
        ordering = ["-date_debut"]


class EvaluationIntervenant(models.Model):
    """Évaluation d'un intervenant par un responsable (les participants évaluent par la fiche de satisfaction, Lot 2)."""

    intervenant = models.ForeignKey(FormateurDFIR, on_delete=models.CASCADE, related_name="evaluations")
    session = models.ForeignKey("dfir_formations.SessionFormation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    affectation = models.ForeignKey(AffectationIntervenant, on_delete=models.SET_NULL, null=True, blank=True, related_name="evaluations")
    maitrise = models.PositiveSmallIntegerField(help_text="Maîtrise du sujet, 1 à 5")
    pedagogie = models.PositiveSmallIntegerField(help_text="Pédagogie ou qualité des livrables, 1 à 5")
    fiabilite = models.PositiveSmallIntegerField(help_text="Ponctualité et fiabilité, 1 à 5")
    commentaire = models.TextField(blank=True)
    evaluateur = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def moyenne(self):
        return round((self.maitrise + self.pedagogie + self.fiabilite) / 3, 2)


class Vacation(models.Model):
    """État de vacations d'un intervenant externe, transmis au Service financier sous forme de demande de dépense."""

    STATUTS = [("BROUILLON", "Brouillon"), ("TRANSMISE", "Transmise au Service financier"), ("ANNULEE", "Annulée")]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    intervenant = models.ForeignKey(FormateurDFIR, on_delete=models.PROTECT, related_name="vacations")
    periode_debut = models.DateField()
    periode_fin = models.DateField()
    objet = models.CharField(max_length=255)
    statut = models.CharField(max_length=10, choices=STATUTS, default="BROUILLON")
    dossier_depense = models.ForeignKey("expenses.DossierDepense", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    observation = models.TextField(blank=True)
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    transmise_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    transmise_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def montant(self):
        return sum((l.montant for l in self.lignes.all()), 0)

    @property
    def heures(self):
        return sum((l.heures for l in self.lignes.all()), 0)


class LigneVacation(models.Model):
    vacation = models.ForeignKey(Vacation, on_delete=models.CASCADE, related_name="lignes")
    session = models.ForeignKey("dfir_formations.SessionFormation", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    affectation = models.ForeignKey(AffectationIntervenant, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    libelle = models.CharField(max_length=255)
    heures = models.DecimalField(max_digits=7, decimal_places=1)
    tarif_horaire = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["id"]

    @property
    def montant(self):
        return (self.heures * self.tarif_horaire).quantize(self.tarif_horaire)
