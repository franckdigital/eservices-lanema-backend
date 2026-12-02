import uuid

from django.conf import settings
from django.db import models

from dfir_formations.models import Formation, SessionFormation
from dfir_participants.models import ParticipantDFIR


class Lecon(models.Model):
    """Une leçon e-learning rattachée à une formation du catalogue. Un
    participant y accède dès lors qu'il est inscrit (InscriptionParticipant,
    hors abandon) à une session de cette formation."""

    TYPE_CHOICES = [
        ("VIDEO", "Vidéo"),
        ("DOCUMENT", "Document"),
        ("TEXTE", "Texte"),
    ]

    formation = models.ForeignKey(Formation, on_delete=models.CASCADE, related_name="lecons")
    titre = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    type_contenu = models.CharField(max_length=10, choices=TYPE_CHOICES, default="VIDEO")
    url_contenu = models.URLField(blank=True, help_text="Lien vidéo, document ou ressource externe")
    texte_contenu = models.TextField(blank=True, help_text="Contenu texte si type = TEXTE")
    ordre = models.PositiveIntegerField(default=0)
    duree_minutes = models.PositiveIntegerField(default=0)
    date_creation = models.DateTimeField(auto_now_add=True)
    # Lot 8 DFIR
    module = models.ForeignKey("ModuleCours", on_delete=models.SET_NULL, null=True, blank=True, related_name="lecons")
    ressource = models.ForeignKey("RessourcePedagogique", on_delete=models.SET_NULL, null=True, blank=True, related_name="lecons",
                                  help_text="Ressource de la bibliothèque (sa version validée est servie aux apprenants)")
    publiee = models.BooleanField(default=True)

    class Meta:
        ordering = ["formation_id", "ordre", "id"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.formation.titre} - {self.titre}"


class ClasseVirtuelle(models.Model):
    """Classe virtuelle (visioconférence) rattachée à une session de
    formation — un lien externe (Google Meet, Teams...), pas d'intégration
    API : le formateur/l'encadrement colle simplement le lien de la réunion."""

    PROVIDER_CHOICES = [
        ("GOOGLE_MEET", "Google Meet"),
        ("TEAMS", "Microsoft Teams"),
        ("ZOOM", "Zoom"),
        ("AUTRE", "Autre"),
    ]

    session = models.ForeignKey(SessionFormation, on_delete=models.CASCADE, related_name="classes_virtuelles")
    titre = models.CharField(max_length=255)
    provider = models.CharField(max_length=15, choices=PROVIDER_CHOICES, default="GOOGLE_MEET")
    date_debut = models.DateTimeField()
    date_fin = models.DateTimeField(null=True, blank=True)
    join_url = models.URLField()
    compte_rendu = models.TextField(blank=True)
    date_creation = models.DateTimeField(auto_now_add=True)
    # Lot 8 DFIR
    description = models.TextField(blank=True)
    supports = models.ManyToManyField("RessourcePedagogique", blank=True, related_name="classes_virtuelles")
    enregistrement_url = models.URLField(blank=True)
    invitations_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-date_debut"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.titre} - {self.date_debut}"


class ProgressionLecon(models.Model):
    """Suivi personnel d'un participant sur une leçon : vue ou non, note
    personnelle libre (ses propres annotations, pas une évaluation)."""

    participant = models.ForeignKey(ParticipantDFIR, on_delete=models.CASCADE, related_name="progressions")
    lecon = models.ForeignKey(Lecon, on_delete=models.CASCADE, related_name="progressions")
    vu = models.BooleanField(default=False)
    date_vu = models.DateTimeField(null=True, blank=True)
    note_personnelle = models.TextField(blank=True)

    class Meta:
        unique_together = ("participant", "lecon")
        ordering = ["-id"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.participant} - {self.lecon}"


class CertificatFormation(models.Model):
    """Certificat délivré à un participant pour une inscription (session)
    donnée — généralement après réussite. Le PDF est généré à la demande
    (non stocké), la vérification publique se fait via `code_verification`."""

    inscription = models.OneToOneField(
        "dfir_formations.InscriptionParticipant", on_delete=models.CASCADE, related_name="certificat"
    )
    TYPES = [("CERTIFICAT", "Certificat de réussite"), ("ATTESTATION", "Attestation de participation")]

    numero = models.CharField(max_length=50, unique=True)
    type_document = models.CharField(max_length=12, choices=TYPES, default="CERTIFICAT")
    annule = models.BooleanField(default=False)
    motif_annulation = models.CharField(max_length=255, blank=True)
    code_verification = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    date_delivrance = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_delivrance"]

    def __str__(self) -> str:  # pragma: no cover
        return self.numero



# ====================================================================== Lot 8 DFIR : bibliothèque, cours, quiz, forum
class RessourcePedagogique(models.Model):
    TYPES = [("SUPPORT", "Support de cours"), ("PRESENTATION", "Présentation"), ("GUIDE", "Guide"), ("VIDEO", "Vidéo"), ("EXERCICE", "Exercice"),
             ("QUESTIONNAIRE", "Questionnaire"), ("AUTRE", "Autre")]
    DIFFUSIONS = [("APPRENANTS", "Apprenants inscrits"), ("INTERNE", "Équipe pédagogique seulement")]

    code = models.CharField(max_length=30, unique=True)
    titre = models.CharField(max_length=255)
    type_ressource = models.CharField(max_length=15, choices=TYPES, default="SUPPORT")
    description = models.TextField(blank=True)
    domaine = models.ForeignKey("dfir_socle.Referentiel", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    formations = models.ManyToManyField(Formation, blank=True, related_name="ressources")
    diffusion = models.CharField(max_length=12, choices=DIFFUSIONS, default="APPRENANTS")
    auteur = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    archivee = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["titre"]

    def version_en_vigueur(self):
        return self.versions.filter(statut="VALIDEE").order_by("-numero").first()


class VersionRessource(models.Model):
    STATUTS = [("BROUILLON", "En rédaction"), ("A_VALIDER", "À valider"), ("VALIDEE", "Validée (en vigueur)"), ("REMPLACEE", "Remplacée"), ("REJETEE", "Rejetée")]

    ressource = models.ForeignKey(RessourcePedagogique, on_delete=models.CASCADE, related_name="versions")
    numero = models.PositiveIntegerField()
    fichier = models.FileField(upload_to="dfir/bibliotheque/%Y/", null=True, blank=True)
    url = models.URLField(blank=True, help_text="Vidéo ou ressource hébergée ailleurs")
    commentaire = models.CharField(max_length=255, blank=True)
    statut = models.CharField(max_length=10, choices=STATUTS, default="BROUILLON")
    depose_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    valide_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_le = models.DateTimeField(null=True, blank=True)
    motif = models.CharField(max_length=255, blank=True)
    telechargements = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-numero"]
        constraints = [models.UniqueConstraint(fields=["ressource", "numero"], name="uniq_version_ressource")]


class ModuleCours(models.Model):
    formation = models.ForeignKey(Formation, on_delete=models.CASCADE, related_name="modules")
    titre = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    ordre = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["formation_id", "ordre", "id"]


class Quiz(models.Model):
    formation = models.ForeignKey(Formation, on_delete=models.CASCADE, related_name="quiz")
    module = models.ForeignKey(ModuleCours, on_delete=models.SET_NULL, null=True, blank=True, related_name="quiz")
    titre = models.CharField(max_length=255)
    consignes = models.TextField(blank=True)
    ordre = models.PositiveIntegerField(default=1)
    seuil_reussite = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Score minimal en % ; vide = pas de seuil (quiz d'entraînement)")
    tentatives_max = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Vide = illimité")
    publie = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["formation_id", "ordre", "id"]


class QuestionQuiz(models.Model):
    TYPES = [("UNIQUE", "Choix unique"), ("MULTIPLE", "Choix multiple"), ("VRAI_FAUX", "Vrai ou faux")]

    quiz = models.ForeignKey(Quiz, on_delete=models.CASCADE, related_name="questions")
    enonce = models.TextField()
    type_question = models.CharField(max_length=10, choices=TYPES, default="UNIQUE")
    points = models.PositiveSmallIntegerField(default=1)
    explication = models.TextField(blank=True, help_text="Affichée après la tentative")
    ordre = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["quiz_id", "ordre", "id"]


class ChoixQuestion(models.Model):
    question = models.ForeignKey(QuestionQuiz, on_delete=models.CASCADE, related_name="choix")
    libelle = models.CharField(max_length=500)
    correct = models.BooleanField(default=False)
    ordre = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["question_id", "ordre", "id"]


class TentativeQuiz(models.Model):
    quiz = models.ForeignKey(Quiz, on_delete=models.CASCADE, related_name="tentatives")
    participant = models.ForeignKey(ParticipantDFIR, on_delete=models.CASCADE, related_name="tentatives_quiz")
    reponses = models.JSONField(default=dict, help_text="{question_id: [choix_id, ...]}")
    points = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    points_max = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    score = models.DecimalField(max_digits=5, decimal_places=1, default=0, help_text="%")
    reussi = models.BooleanField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class FilForum(models.Model):
    TYPES = [("QUESTION", "Question"), ("DISCUSSION", "Discussion"), ("ANNONCE", "Annonce")]

    formation = models.ForeignKey(Formation, on_delete=models.CASCADE, related_name="fils_forum")
    type_fil = models.CharField(max_length=10, choices=TYPES, default="QUESTION")
    titre = models.CharField(max_length=255)
    auteur = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    epingle = models.BooleanField(default=False)
    ferme = models.BooleanField(default=False)
    resolu = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    dernier_message_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-epingle", "-dernier_message_le"]


class MessageForum(models.Model):
    fil = models.ForeignKey(FilForum, on_delete=models.CASCADE, related_name="messages")
    auteur = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    contenu = models.TextField()
    reponse_acceptee = models.BooleanField(default=False)
    masque = models.BooleanField(default=False)
    motif_masquage = models.CharField(max_length=255, blank=True)
    masque_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
