from django.contrib.auth.models import User
from django.db import models

APPROBATEUR_CHOICES = [
    ("SUPERIEUR", "Supérieur hiérarchique du demandeur"),
    ("RESP_FINANCIER", "Responsable du Service financier"),
    ("DAAF", "DAAF"),
    ("AGENT_COMPTABLE", "Agent comptable"),
    ("DG", "Directeur général"),
    ("FONCTION", "Titulaire d'une fonction métier (ex. DFIR)"),
]


class CircuitValidation(models.Model):
    code = models.CharField(max_length=50, unique=True, help_text="Ex: DEPENSE, VIREMENT_CREDIT")
    libelle = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:  # pragma: no cover
        return self.code

    def etapes_pour(self, montant):
        """Étapes applicables au montant donné, dans l'ordre."""
        res = []
        for e in self.etapes.all():
            if montant is None:
                montant_ok = True
            else:
                montant_ok = montant >= e.montant_min and (e.montant_max is None or montant <= e.montant_max)
            if montant_ok:
                res.append(e)
        return res


class EtapeCircuit(models.Model):
    circuit = models.ForeignKey(CircuitValidation, on_delete=models.CASCADE, related_name="etapes")
    ordre = models.PositiveSmallIntegerField(default=1)
    libelle = models.CharField(max_length=200)
    approbateur = models.CharField(max_length=20, choices=APPROBATEUR_CHOICES)
    montant_min = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    montant_max = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True, help_text="Vide = sans plafond")
    delegable = models.BooleanField(default=False, help_text="Peut être exercée par un délégataire du titulaire")
    fonction = models.CharField(max_length=40, blank=True, help_text="Code de la fonction métier quand l'approbateur est « FONCTION » (ex. DFIR_CHEF_FORMATION)")
    delai_jours = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Délai de traitement de l'étape (jours) ; vide = sans délai")

    class Meta:
        ordering = ["circuit", "ordre", "id"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.circuit.code} #{self.ordre} {self.libelle}"


class Delegation(models.Model):
    delegant = models.ForeignKey(User, on_delete=models.CASCADE, related_name="delegations_donnees")
    delegataire = models.ForeignKey(User, on_delete=models.CASCADE, related_name="delegations_recues")
    circuit = models.ForeignKey(
        CircuitValidation, on_delete=models.CASCADE, null=True, blank=True, related_name="delegations",
        help_text="Vide = tous les circuits",
    )
    date_debut = models.DateField()
    date_fin = models.DateField()
    motif = models.CharField(max_length=255, blank=True)
    revoquee = models.BooleanField(default=False)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_debut", "-id"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.delegant} -> {self.delegataire}"

    def est_active(self, jour):
        return (not self.revoquee) and self.date_debut <= jour <= self.date_fin


class InstanceValidation(models.Model):
    STATUT_CHOICES = [
        ("EN_COURS", "En cours"),
        ("APPROUVEE", "Approuvée"),
        ("REJETEE", "Rejetée"),
        ("ANNULEE", "Annulée"),
    ]

    circuit = models.ForeignKey(CircuitValidation, on_delete=models.PROTECT, related_name="instances")
    objet_type = models.CharField(max_length=100, help_text="Ex: daaf_finance.Depense")
    objet_id = models.PositiveIntegerField(null=True, blank=True)
    objet_ref = models.CharField(max_length=100, blank=True)
    libelle = models.CharField(max_length=255, blank=True)
    montant = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    devise = models.CharField(max_length=10, default="XOF")
    demandeur = models.ForeignKey(User, on_delete=models.PROTECT, related_name="validations_demandees")
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default="EN_COURS")
    created_at = models.DateTimeField(auto_now_add=True)
    termine_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.circuit.code} {self.objet_ref or self.pk}"


class ActionValidation(models.Model):
    DECISION_CHOICES = [("APPROUVE", "Approuvé"), ("REJETE", "Rejeté")]

    instance = models.ForeignKey(InstanceValidation, on_delete=models.CASCADE, related_name="actions")
    etape = models.ForeignKey(EtapeCircuit, on_delete=models.PROTECT, related_name="+")
    acteur = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    au_titre_de = models.ForeignKey(
        User, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
        help_text="Délégant, si l'action est exercée par délégation",
    )
    decision = models.CharField(max_length=10, choices=DECISION_CHOICES)
    commentaire = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class JournalOperation(models.Model):
    """Journal d'audit généralisé : qui a fait quoi, sur quel objet, quand."""

    ACTION_CHOICES = [
        ("CREATE", "Création"),
        ("UPDATE", "Modification"),
        ("DELETE", "Suppression"),
        ("VALIDATE", "Validation"),
        ("REJECT", "Rejet"),
        ("CLOSE", "Clôture"),
        ("OPEN", "Ouverture"),
        ("LOCK", "Verrouillage"),
        ("SYNC", "Synchronisation"),
        ("VIEW", "Consultation de données sensibles"),
        ("OTHER", "Autre"),
    ]

    acteur = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    acteur_nom = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=10, choices=ACTION_CHOICES, default="OTHER")
    modele = models.CharField(max_length=100)
    objet_id = models.CharField(max_length=50, blank=True)
    objet_repr = models.CharField(max_length=255, blank=True)
    changements = models.JSONField(default=dict, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Opération journalisée"
        verbose_name_plural = "Journal des opérations"
