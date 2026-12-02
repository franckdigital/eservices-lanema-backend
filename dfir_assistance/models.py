import uuid

from django.conf import settings
from django.db import models

from dfir_participants.models import EntrepriseDFIR


class MissionAssistance(models.Model):
    """Mission d'assistance technique. Lot 6 DFIR : préparation, ordre de mission validé, terrain, rapport validé, clôture."""

    STATUT_CHOICES = [
        ("PREPARATION", "En préparation"),
        ("OM_VALIDATION", "Ordre de mission en validation"),
        ("PLANIFIEE", "Planifiée (ordre de mission validé)"),
        ("EN_COURS", "En cours"),
        ("RAPPORT", "Rapport en cours"),
        ("RAPPORT_VALIDATION", "Rapport en validation"),
        ("TERMINEE", "Terminée"),
        ("ANNULEE", "Annulée"),
    ]

    reference = models.CharField(max_length=50, unique=True)
    entreprise = models.ForeignKey(EntrepriseDFIR, on_delete=models.CASCADE, related_name="missions_assistance")
    date_demande = models.DateTimeField(auto_now_add=True)
    date_debut = models.DateTimeField(null=True, blank=True)
    date_fin = models.DateTimeField(null=True, blank=True)
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default="EN_COURS")
    diagnostic_realise = models.BooleanField(default=False)
    plan_amelioration_elabore = models.BooleanField(default=False)
    satisfaction = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Note sur 5")
    # Lot 6 DFIR
    demande = models.ForeignKey("DemandeAssistance", on_delete=models.SET_NULL, null=True, blank=True, related_name="missions")
    objet = models.CharField(max_length=255, blank=True)
    objectifs = models.TextField(blank=True)
    lieu = models.CharField(max_length=255, blank=True)
    moyens = models.TextField(blank=True, help_text="Moyens matériels, véhicule, équipements, étalons...")
    date_debut_prevue = models.DateField(null=True, blank=True)
    date_fin_prevue = models.DateField(null=True, blank=True)
    chef_mission = models.ForeignKey("dfir_formateurs.FormateurDFIR", on_delete=models.SET_NULL, null=True, blank=True, related_name="missions_dirigees")
    contact = models.ForeignKey("dfir_participants.ContactEntreprise", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    numero_om = models.CharField(max_length=30, blank=True)
    instance_om = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    compte_rendu = models.TextField(blank=True)
    rapport_final = models.FileField(upload_to="dfir/missions/%Y/", null=True, blank=True)
    synthese_rapport = models.TextField(blank=True)
    instance_rapport = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    motif = models.TextField(blank=True)
    dossier_frais = models.ForeignKey("expenses.DossierDepense", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["-date_demande"]

    def __str__(self) -> str:  # pragma: no cover
        return self.reference


class DemandeAssistance(models.Model):
    STATUTS = [("BROUILLON", "Brouillon"), ("EN_VALIDATION", "En validation"), ("VALIDEE", "Validée"), ("REJETEE", "Rejetée"),
               ("MISSION", "Mission ouverte"), ("ANNULEE", "Annulée")]

    numero = models.CharField(max_length=30, unique=True, blank=True, null=True)
    entreprise = models.ForeignKey(EntrepriseDFIR, on_delete=models.PROTECT, related_name="demandes_assistance")
    contact = models.ForeignKey("dfir_participants.ContactEntreprise", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    type_prestation = models.ForeignKey("dfir_socle.Referentiel", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                        limit_choices_to={"type_referentiel": "CATEGORIE_PRESTATION"})
    domaine = models.ForeignKey("dfir_socle.Referentiel", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    objet = models.CharField(max_length=255)
    besoin = models.TextField()
    lieu = models.CharField(max_length=255, blank=True)
    delai_souhaite = models.CharField(max_length=120, blank=True)
    # qualification (service Assistance technique)
    qualification = models.TextField(blank=True)
    expert_propose = models.ForeignKey("dfir_formateurs.FormateurDFIR", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    faisable = models.BooleanField(null=True, blank=True)
    duree_estimee_jours = models.PositiveIntegerField(null=True, blank=True)
    statut = models.CharField(max_length=15, choices=STATUTS, default="BROUILLON")
    motif = models.TextField(blank=True)
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]


class DiagnosticMission(models.Model):
    mission = models.ForeignKey(MissionAssistance, on_delete=models.CASCADE, related_name="diagnostics")
    date_diagnostic = models.DateField()
    perimetre = models.CharField(max_length=255, blank=True)
    constats = models.TextField()
    points_forts = models.TextField(blank=True)
    points_amelioration = models.TextField(blank=True)
    recommandations = models.TextField(blank=True)
    realise_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_diagnostic"]


class ActionAmelioration(models.Model):
    """Action du plan d'amélioration proposé à l'entreprise ; le suivi se fait avec elle après la mission."""

    PRIORITES = [(1, "Haute"), (2, "Moyenne"), (3, "Basse")]
    STATUTS = [("A_FAIRE", "À faire"), ("EN_COURS", "En cours"), ("REALISEE", "Réalisée"), ("ABANDONNEE", "Abandonnée")]
    EFFICACITES = [("EFFICACE", "Efficace"), ("PARTIELLE", "Partiellement efficace"), ("INEFFICACE", "Inefficace")]

    mission = models.ForeignKey(MissionAssistance, on_delete=models.CASCADE, related_name="actions")
    intitule = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    responsable = models.CharField(max_length=255, blank=True, help_text="Responsable côté entreprise")
    echeance = models.DateField(null=True, blank=True)
    priorite = models.PositiveSmallIntegerField(choices=PRIORITES, default=2)
    statut = models.CharField(max_length=12, choices=STATUTS, default="A_FAIRE")
    avancement = models.PositiveSmallIntegerField(default=0, help_text="%")
    commentaire_suivi = models.TextField(blank=True)
    efficacite = models.CharField(max_length=12, choices=EFFICACITES, blank=True)
    mis_a_jour_le = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["priorite", "echeance"]


class EnqueteSatisfaction(models.Model):
    """Enquête de satisfaction de fin de mission : lien unique, sans compte."""

    mission = models.OneToOneField(MissionAssistance, on_delete=models.CASCADE, related_name="enquete")
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    destinataire = models.EmailField(blank=True)
    envoyee_le = models.DateTimeField(null=True, blank=True)
    repondu_le = models.DateTimeField(null=True, blank=True)
    note_qualite = models.PositiveSmallIntegerField(null=True, blank=True)
    note_delais = models.PositiveSmallIntegerField(null=True, blank=True)
    note_expertise = models.PositiveSmallIntegerField(null=True, blank=True)
    note_globale = models.PositiveSmallIntegerField(null=True, blank=True)
    recommanderait = models.BooleanField(null=True, blank=True)
    commentaire = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
