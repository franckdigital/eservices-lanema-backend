import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from dfir_formateurs.models import FormateurDFIR
from dfir_participants.models import EntrepriseDFIR, ParticipantDFIR


class Formation(models.Model):
    TYPE_CHOICES = [
        ("INTER_ENTREPRISE", "Inter-entreprises"),
        ("INTRA_ENTREPRISE", "Intra-entreprise"),
        ("SUR_MESURE", "Sur mesure"),
    ]
    MODALITE_CHOICES = [
        ("PRESENTIEL", "Présentiel"),
        ("EN_LIGNE", "En ligne"),
        ("HYBRIDE", "Hybride"),
    ]

    reference = models.CharField(max_length=50, unique=True)
    titre = models.CharField(max_length=255)
    type_formation = models.CharField(max_length=20, choices=TYPE_CHOICES, default="INTER_ENTREPRISE")
    modalite = models.CharField(max_length=15, choices=MODALITE_CHOICES, default="PRESENTIEL")
    certifiante = models.BooleanField(default=False)
    duree_heures = models.DecimalField(max_digits=6, decimal_places=1, default=0)
    date_creation = models.DateTimeField(auto_now_add=True)
    # Lot 2 DFIR : fiche catalogue
    domaine = models.ForeignKey("dfir_socle.Referentiel", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                limit_choices_to={"type_referentiel": "DOMAINE_FORMATION"})
    objectifs = models.TextField(blank=True)
    prerequis = models.TextField(blank=True)
    programme = models.TextField(blank=True)
    public_cible = models.TextField(blank=True)
    prestation = models.ForeignKey("revenue.Prestation", on_delete=models.SET_NULL, null=True, blank=True, related_name="formations_dfir",
                                   help_text="Prestation du catalogue LANEMA portant le tarif")
    note_reussite = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True,
                                        help_text="Note finale minimale sur 20 pour réussir. Vide = réussite décidée par le formateur.")
    assiduite_min = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Assiduité minimale en % pour réussir. Vide = non contrôlée.")
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["titre"]

    def __str__(self) -> str:  # pragma: no cover
        return self.titre


class SessionFormation(models.Model):
    STATUT_CHOICES = [
        ("PLANIFIEE", "Planifiée"),
        ("EN_COURS", "En cours"),
        ("TERMINEE", "Terminée"),
        ("ANNULEE", "Annulée"),
    ]

    formation = models.ForeignKey(Formation, on_delete=models.CASCADE, related_name="sessions")
    formateur = models.ForeignKey(
        FormateurDFIR, on_delete=models.SET_NULL, null=True, blank=True, related_name="sessions"
    )
    entreprise = models.ForeignKey(
        EntrepriseDFIR, on_delete=models.SET_NULL, null=True, blank=True, related_name="sessions_formation"
    )
    date_debut = models.DateTimeField()
    date_fin_prevue = models.DateTimeField(null=True, blank=True)
    date_fin_reelle = models.DateTimeField(null=True, blank=True)
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default="PLANIFIEE")
    capacite_max = models.PositiveIntegerField(default=0)
    evaluation_formateur = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Note sur 5")
    evaluation_session = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Satisfaction sur 5")
    cout_revient = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    # Lot 2 DFIR
    code = models.CharField(max_length=30, blank=True)
    formateurs_associes = models.ManyToManyField(FormateurDFIR, blank=True, related_name="sessions_associees")
    salle = models.ForeignKey("daaf_moyens_generaux.Salle", on_delete=models.SET_NULL, null=True, blank=True, related_name="sessions_dfir")
    lieu = models.CharField(max_length=255, blank=True, help_text="Lieu hors LANEMA (site client) ou lien de connexion")
    demande = models.ForeignKey("DemandeFormation", on_delete=models.SET_NULL, null=True, blank=True, related_name="sessions")
    ligne_plan = models.ForeignKey("LignePlanFormation", on_delete=models.SET_NULL, null=True, blank=True, related_name="sessions")
    convocations_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-date_debut"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.formation.titre} - {self.date_debut}"


class InscriptionParticipant(models.Model):
    STATUTS = [("INSCRIT", "Inscrit"), ("LISTE_ATTENTE", "Liste d'attente"), ("ANNULE", "Annulé")]

    session = models.ForeignKey(SessionFormation, on_delete=models.CASCADE, related_name="inscriptions")
    participant = models.ForeignKey(ParticipantDFIR, on_delete=models.CASCADE, related_name="inscriptions")
    present = models.BooleanField(null=True, blank=True)
    reussite = models.BooleanField(null=True, blank=True)
    certifie = models.BooleanField(default=False)
    abandon = models.BooleanField(default=False)

    # Fiche de satisfaction : lien public unique envoyé au participant (aucun
    # compte requis) pour évaluer la formation et le formateur après la session.
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    note_formateur = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Note sur 5")
    note_session = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Note sur 5")
    commentaire = models.TextField(blank=True)
    date_evaluation = models.DateTimeField(null=True, blank=True)
    # Lot 2 DFIR
    statut = models.CharField(max_length=15, choices=STATUTS, default="INSCRIT")
    rang_attente = models.PositiveIntegerField(null=True, blank=True)
    date_inscription = models.DateTimeField(default=timezone.now)
    note_initiale = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, help_text="Sur 20")
    note_finale = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, help_text="Sur 20")
    observation = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-id"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.participant} - {self.session}"


class SupportPedagogique(models.Model):
    TYPE_CHOICES = [
        ("DOCUMENT", "Document"),
        ("VIDEO", "Vidéo"),
        ("QUIZ", "Quiz"),
        ("AUTRE", "Autre"),
    ]

    formation = models.ForeignKey(
        Formation, on_delete=models.SET_NULL, null=True, blank=True, related_name="supports"
    )
    titre = models.CharField(max_length=255)
    type_contenu = models.CharField(max_length=20, choices=TYPE_CHOICES, default="DOCUMENT")
    date_creation = models.DateTimeField(auto_now_add=True)
    date_derniere_maj = models.DateTimeField(null=True, blank=True)
    nombre_telechargements = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-date_creation"]

    def __str__(self) -> str:  # pragma: no cover
        return self.titre


# ====================================================================== Lot 2 DFIR
class DemandeFormation(models.Model):
    """Besoin de formation exprimé par une entreprise, un particulier ou un service du LANEMA."""

    ORIGINES = [("ENTREPRISE", "Entreprise"), ("PARTICULIER", "Particulier"), ("INTERNE", "Personnel du LANEMA")]
    LIEUX = [("LANEMA", "Locaux du LANEMA"), ("SITE_CLIENT", "Site du client"), ("EN_LIGNE", "En ligne")]
    STATUTS = [("BROUILLON", "Brouillon"), ("EN_VALIDATION", "En validation"), ("VALIDEE", "Validée"), ("REJETEE", "Rejetée"),
               ("PLANIFIEE", "Planifiée"), ("ANNULEE", "Annulée")]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    origine = models.CharField(max_length=15, choices=ORIGINES, default="ENTREPRISE")
    entreprise = models.ForeignKey(EntrepriseDFIR, on_delete=models.SET_NULL, null=True, blank=True, related_name="demandes_formation")
    contact_nom = models.CharField(max_length=255)
    contact_email = models.EmailField(blank=True)
    contact_telephone = models.CharField(max_length=40, blank=True)
    formation = models.ForeignKey(Formation, on_delete=models.SET_NULL, null=True, blank=True, related_name="demandes",
                                  help_text="Formation du catalogue demandée ; vide = besoin sur mesure")
    intitule = models.CharField(max_length=255)
    besoin = models.TextField()
    nombre_participants = models.PositiveIntegerField(default=1)
    periode_souhaitee = models.CharField(max_length=120, blank=True)
    lieu_souhaite = models.CharField(max_length=15, choices=LIEUX, default="LANEMA")
    # analyse (service Formation)
    responsable = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    analyse = models.TextField(blank=True)
    faisable = models.BooleanField(null=True, blank=True)
    programme_propose = models.TextField(blank=True)
    statut = models.CharField(max_length=15, choices=STATUTS, default="BROUILLON")
    motif = models.TextField(blank=True)
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.numero} {self.intitule}"


class SeanceSession(models.Model):
    """Séance d'une session (demi-journée, journée...) : salle réservée et émargement."""

    session = models.ForeignKey(SessionFormation, on_delete=models.CASCADE, related_name="seances")
    date = models.DateField()
    heure_debut = models.TimeField()
    heure_fin = models.TimeField()
    intitule = models.CharField(max_length=255, blank=True)
    formateur = models.ForeignKey(FormateurDFIR, on_delete=models.SET_NULL, null=True, blank=True, related_name="seances")
    salle = models.ForeignKey("daaf_moyens_generaux.Salle", on_delete=models.SET_NULL, null=True, blank=True, related_name="seances_dfir")
    reservation = models.OneToOneField("daaf_moyens_generaux.ReservationSalle", on_delete=models.SET_NULL, null=True, blank=True, related_name="seance_dfir")
    emargement_clos = models.BooleanField(default=False)

    class Meta:
        ordering = ["date", "heure_debut"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.session} - {self.date}"


class Emargement(models.Model):
    seance = models.ForeignKey(SeanceSession, on_delete=models.CASCADE, related_name="emargements")
    inscription = models.ForeignKey(InscriptionParticipant, on_delete=models.CASCADE, related_name="emargements")
    present = models.BooleanField(default=False)
    retard = models.BooleanField(default=False)
    motif_absence = models.CharField(max_length=255, blank=True)
    saisi_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    saisi_le = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["seance", "inscription"], name="uniq_emargement_dfir")]


class PlanFormation(models.Model):
    """Plan annuel de formation de la DFIR."""

    STATUTS = [("BROUILLON", "Brouillon"), ("VALIDE", "Validé"), ("CLOTURE", "Clôturé")]

    annee = models.PositiveIntegerField(unique=True)
    titre = models.CharField(max_length=255)
    objectifs = models.TextField(blank=True)
    statut = models.CharField(max_length=10, choices=STATUTS, default="BROUILLON")
    valide_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-annee"]


class LignePlanFormation(models.Model):
    TRIMESTRES = [(1, "T1"), (2, "T2"), (3, "T3"), (4, "T4")]

    plan = models.ForeignKey(PlanFormation, on_delete=models.CASCADE, related_name="lignes")
    formation = models.ForeignKey(Formation, on_delete=models.SET_NULL, null=True, blank=True, related_name="lignes_plan")
    intitule = models.CharField(max_length=255)
    public_cible = models.CharField(max_length=255, blank=True)
    trimestre = models.PositiveSmallIntegerField(choices=TRIMESTRES, default=1)
    sessions_prevues = models.PositiveIntegerField(default=1)
    participants_prevus = models.PositiveIntegerField(default=0)
    budget_prevu = models.DecimalField(max_digits=14, decimal_places=2, default=0, help_text="Coût prévisionnel (FCFA)")
    recettes_prevues = models.DecimalField(max_digits=14, decimal_places=2, default=0, help_text="Recettes prévisionnelles (FCFA)")
    responsable = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["trimestre", "intitule"]
