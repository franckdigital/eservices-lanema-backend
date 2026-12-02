import uuid

from django.conf import settings
from django.db import models

from dfir_formations.models import Formation
from dfir_participants.models import EntrepriseDFIR, ParticipantDFIR


class ReclamationDFIR(models.Model):
    STATUT_CHOICES = [
        ("OUVERTE", "Enregistrée"),
        ("EN_TRAITEMENT", "Qualifiée, en traitement"),
        ("REPONDUE", "Réponse apportée"),
        ("TRAITEE", "Clôturée"),
    ]
    CANAUX = [("EMAIL", "E-mail"), ("TELEPHONE", "Téléphone"), ("COURRIER", "Courrier"), ("VISITE", "Visite"), ("ENQUETE", "Enquête de satisfaction")]
    DOMAINES = [("FORMATION", "Formation"), ("ASSISTANCE", "Assistance technique"), ("ETUDE", "Étude ou recherche"), ("AUTRE", "Autre")]
    GRAVITES = [("FAIBLE", "Faible"), ("MOYENNE", "Moyenne"), ("ELEVEE", "Élevée")]

    entreprise = models.ForeignKey(
        EntrepriseDFIR, on_delete=models.SET_NULL, null=True, blank=True, related_name="reclamations_dfir"
    )
    participant = models.ForeignKey(
        ParticipantDFIR, on_delete=models.SET_NULL, null=True, blank=True, related_name="reclamations_dfir"
    )
    description = models.TextField()
    date_reception = models.DateField(auto_now_add=True)
    date_traitement = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default="OUVERTE")
    # Lot 9 DFIR
    numero = models.CharField(max_length=30, unique=True, null=True, blank=True)
    objet = models.CharField(max_length=255, blank=True)
    canal = models.CharField(max_length=10, choices=CANAUX, default="EMAIL")
    domaine = models.CharField(max_length=10, choices=DOMAINES, default="FORMATION")
    contact_nom = models.CharField(max_length=255, blank=True)
    contact_email = models.EmailField(blank=True)
    session = models.ForeignKey("dfir_formations.SessionFormation", on_delete=models.SET_NULL, null=True, blank=True, related_name="reclamations")
    mission = models.ForeignKey("dfir_assistance.MissionAssistance", on_delete=models.SET_NULL, null=True, blank=True, related_name="reclamations")
    gravite = models.CharField(max_length=10, choices=GRAVITES, blank=True)
    fondee = models.BooleanField(null=True, blank=True)
    responsable = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    delai_jours = models.PositiveSmallIntegerField(default=15, help_text="Délai de réponse visé (hypothèse à valider)")
    analyse = models.TextField(blank=True)
    reponse = models.TextField(blank=True)
    date_reponse = models.DateField(null=True, blank=True)
    enregistree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["-date_reception"]

    def __str__(self) -> str:  # pragma: no cover
        return f"Reclamation - {self.date_reception}"


class AmeliorationProgramme(models.Model):
    formation = models.ForeignKey(
        Formation, on_delete=models.SET_NULL, null=True, blank=True, related_name="ameliorations"
    )
    description = models.TextField()
    date_mise_en_oeuvre = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_mise_en_oeuvre"]

    def __str__(self) -> str:  # pragma: no cover
        return f"Amelioration - {self.formation}"


class AuditDFIR(models.Model):
    RESULTAT_CHOICES = [
        ("CONFORME", "Conforme"),
        ("NON_CONFORME", "Non conforme"),
        ("CONFORME_AVEC_RESERVES", "Conforme avec réserves"),
    ]

    reference = models.CharField(max_length=50, unique=True)
    type_audit = models.CharField(max_length=100, blank=True)
    date_audit = models.DateField()
    resultat = models.CharField(max_length=25, choices=RESULTAT_CHOICES, default="CONFORME")

    class Meta:
        ordering = ["-date_audit"]

    def __str__(self) -> str:  # pragma: no cover
        return self.reference



# ====================================================================== Lot 9 DFIR
class Questionnaire(models.Model):
    CIBLES = [("FORMATION", "Formation"), ("MISSION", "Mission d'assistance"), ("ETUDE", "Étude"), ("AUTRE", "Autre")]

    code = models.CharField(max_length=30, unique=True)
    titre = models.CharField(max_length=255)
    cible = models.CharField(max_length=10, choices=CIBLES, default="FORMATION")
    introduction = models.TextField(blank=True)
    actif = models.BooleanField(default=True)
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["titre"]


class CritereQuestionnaire(models.Model):
    TYPES = [("ECHELLE", "Échelle"), ("OUI_NON", "Oui / non"), ("TEXTE", "Texte libre")]

    questionnaire = models.ForeignKey(Questionnaire, on_delete=models.CASCADE, related_name="criteres")
    libelle = models.CharField(max_length=255)
    type_critere = models.CharField(max_length=10, choices=TYPES, default="ECHELLE")
    echelle_max = models.PositiveSmallIntegerField(default=5)
    obligatoire = models.BooleanField(default=True)
    ordre = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["questionnaire_id", "ordre", "id"]


class EnqueteQualite(models.Model):
    STATUTS = [("OUVERTE", "Ouverte"), ("CLOTUREE", "Clôturée")]

    numero = models.CharField(max_length=30, unique=True)
    questionnaire = models.ForeignKey(Questionnaire, on_delete=models.PROTECT, related_name="enquetes")
    titre = models.CharField(max_length=255)
    session = models.ForeignKey("dfir_formations.SessionFormation", on_delete=models.SET_NULL, null=True, blank=True, related_name="enquetes_qualite")
    mission = models.ForeignKey("dfir_assistance.MissionAssistance", on_delete=models.SET_NULL, null=True, blank=True, related_name="enquetes_qualite")
    projet = models.ForeignKey("dfir_recherche.ProjetRecherche", on_delete=models.SET_NULL, null=True, blank=True, related_name="enquetes_qualite")
    date_cloture = models.DateField(null=True, blank=True, help_text="Date limite de réponse")
    statut = models.CharField(max_length=10, choices=STATUTS, default="OUVERTE")
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class ReponseEnquete(models.Model):
    enquete = models.ForeignKey(EnqueteQualite, on_delete=models.CASCADE, related_name="reponses")
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    destinataire_nom = models.CharField(max_length=255, blank=True)
    destinataire_email = models.EmailField(blank=True)
    envoyee_le = models.DateTimeField(null=True, blank=True)
    repondu_le = models.DateTimeField(null=True, blank=True)
    commentaire = models.TextField(blank=True)

    class Meta:
        ordering = ["id"]


class ValeurCritere(models.Model):
    reponse = models.ForeignKey(ReponseEnquete, on_delete=models.CASCADE, related_name="valeurs")
    critere = models.ForeignKey(CritereQuestionnaire, on_delete=models.CASCADE, related_name="valeurs")
    valeur = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    texte = models.TextField(blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["reponse", "critere"], name="uniq_valeur_critere")]


class NonConformiteDFIR(models.Model):
    ORIGINES = [("RECLAMATION", "Réclamation"), ("AUDIT", "Audit"), ("ENQUETE", "Enquête de satisfaction"), ("CONTROLE", "Contrôle d'une exigence"), ("INTERNE", "Constat interne")]
    GRAVITES = [("MINEURE", "Mineure"), ("MAJEURE", "Majeure"), ("CRITIQUE", "Critique")]
    STATUTS = [("OUVERTE", "Ouverte"), ("ANALYSEE", "Causes analysées"), ("ACTIONS", "Actions en cours"), ("A_VERIFIER", "Efficacité à vérifier"), ("CLOTUREE", "Clôturée")]

    numero = models.CharField(max_length=30, unique=True)
    origine = models.CharField(max_length=12, choices=ORIGINES, default="INTERNE")
    reclamation = models.ForeignKey(ReclamationDFIR, on_delete=models.SET_NULL, null=True, blank=True, related_name="non_conformites")
    audit = models.ForeignKey(AuditDFIR, on_delete=models.SET_NULL, null=True, blank=True, related_name="non_conformites")
    domaine = models.CharField(max_length=10, choices=ReclamationDFIR.DOMAINES, default="FORMATION")
    description = models.TextField()
    gravite = models.CharField(max_length=10, choices=GRAVITES, default="MINEURE")
    date_detection = models.DateField()
    causes = models.TextField(blank=True, help_text="Analyse des causes (5 pourquoi, 5M...)")
    correction = models.TextField(blank=True, help_text="Correction immédiate")
    responsable = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    statut = models.CharField(max_length=12, choices=STATUTS, default="OUVERTE")
    efficace = models.BooleanField(null=True, blank=True)
    verification = models.TextField(blank=True)
    verifie_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    verifie_le = models.DateField(null=True, blank=True)
    nc_dg = models.ForeignKey("dg_qualite.NonConformiteQualite", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                              help_text="Report dans le registre qualité de la Direction générale")
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_detection", "-id"]


class ActionCAPA(models.Model):
    TYPES = [("CORRECTIVE", "Corrective"), ("PREVENTIVE", "Préventive")]
    STATUTS = [("A_FAIRE", "À faire"), ("EN_COURS", "En cours"), ("REALISEE", "Réalisée")]

    non_conformite = models.ForeignKey(NonConformiteDFIR, on_delete=models.CASCADE, related_name="actions")
    type_action = models.CharField(max_length=10, choices=TYPES, default="CORRECTIVE")
    description = models.TextField()
    responsable = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    echeance = models.DateField()
    statut = models.CharField(max_length=10, choices=STATUTS, default="A_FAIRE")
    realisee_le = models.DateField(null=True, blank=True)
    commentaire = models.TextField(blank=True)

    class Meta:
        ordering = ["echeance", "id"]


class ReferentielQualite(models.Model):
    code = models.CharField(max_length=30, unique=True)
    titre = models.CharField(max_length=255)
    version = models.CharField(max_length=40, blank=True)
    description = models.TextField(blank=True)
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]


class ExigenceQualite(models.Model):
    referentiel = models.ForeignKey(ReferentielQualite, on_delete=models.CASCADE, related_name="exigences")
    reference = models.CharField(max_length=40, help_text="Ex. § 7.2.1")
    libelle = models.TextField()
    domaine = models.CharField(max_length=10, choices=ReclamationDFIR.DOMAINES, default="FORMATION")
    responsable = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    applicable = models.BooleanField(default=True)

    class Meta:
        ordering = ["referentiel_id", "reference"]


class ControleExigence(models.Model):
    RESULTATS = [("CONFORME", "Conforme"), ("ECART", "Écart"), ("NON_APPLICABLE", "Non applicable")]

    exigence = models.ForeignKey(ExigenceQualite, on_delete=models.CASCADE, related_name="controles")
    date_controle = models.DateField()
    resultat = models.CharField(max_length=15, choices=RESULTATS)
    constat = models.TextField(blank=True)
    justificatif = models.FileField(upload_to="dfir/qualite/%Y/", null=True, blank=True)
    non_conformite = models.ForeignKey(NonConformiteDFIR, on_delete=models.SET_NULL, null=True, blank=True, related_name="controles")
    controle_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_controle", "-id"]


class PropositionAmelioration(models.Model):
    ORIGINES = [("AGENT", "Agent"), ("ENQUETE", "Enquête de satisfaction"), ("RECLAMATION", "Réclamation"), ("AUDIT", "Audit"), ("NON_CONFORMITE", "Non-conformité"),
                ("REVUE", "Revue de direction")]
    STATUTS = [("PROPOSEE", "Proposée"), ("RETENUE", "Retenue"), ("EN_COURS", "En cours"), ("REALISEE", "Réalisée"), ("REJETEE", "Rejetée")]

    numero = models.CharField(max_length=30, unique=True)
    titre = models.CharField(max_length=255)
    description = models.TextField()
    origine = models.CharField(max_length=15, choices=ORIGINES, default="AGENT")
    domaine = models.CharField(max_length=10, choices=ReclamationDFIR.DOMAINES, default="FORMATION")
    formation = models.ForeignKey(Formation, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    proposee_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    statut = models.CharField(max_length=10, choices=STATUTS, default="PROPOSEE")
    responsable = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    echeance = models.DateField(null=True, blank=True)
    motif = models.TextField(blank=True)
    resultat = models.TextField(blank=True, help_text="Bénéfice constaté")
    realisee_le = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
