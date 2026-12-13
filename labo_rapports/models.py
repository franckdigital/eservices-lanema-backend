"""Rapports d'essai en grille (paramètres x échantillons), au format EN 001-PG 019 du LANEMA (modèle du Laboratoire des Eaux et Environnement).

- ModeleRapport : par service, la liste des paramètres du rapport (unité, méthode, critère d'acceptation, accréditation, calcul), les notes
  et les signataires. Modifiable à tout moment, sans effet sur les relevés déjà ouverts (les lignes y sont recopiées).
- Releve : les résultats d'une fiche d'exécution pour un service, en grille ; les valeurs sont saisies ou calculées, la conformité
  est évaluée selon le critère de la ligne. Le rapport d'essai PDF en est tiré."""
from django.conf import settings
from django.db import models

User = settings.AUTH_USER_MODEL

CRITERES = [("AUCUN", "Pas de critère"), ("MAX", "Maximum (≤)"), ("MIN", "Minimum (≥)"), ("PLAGE", "Plage (min-max)"), ("TEXTE", "Critère en texte (non évalué)")]
MODES = [("SAISIE", "Valeur saisie"), ("CALCUL", "Valeur calculée")]


class ModeleRapport(models.Model):
    service = models.OneToOneField("laboratoires.Laboratoire", on_delete=models.CASCADE, related_name="modele_rapport")
    titre = models.CharField(max_length=255, default="Rapport d'essai")
    code_document = models.CharField(max_length=40, default="EN 001-PG 019")
    version = models.CharField(max_length=10, default="07")
    date_creation = models.DateField(null=True, blank=True, help_text="Date de création / révision du formulaire")
    date_revision = models.DateField(null=True, blank=True, help_text="À réviser le")
    reference_criteres = models.CharField(max_length=500, blank=True)
    notes = models.TextField(blank=True, help_text="Une note par ligne, imprimée sous le tableau des résultats")
    conclusion_generale = models.TextField(blank=True)
    colonnes_par_page = models.PositiveSmallIntegerField(default=4)
    modifie_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.code_document} - {self.service}"


class LigneParametre(models.Model):
    """Champs communs à une ligne de paramètre (modèle et relevé)."""
    ordre = models.PositiveIntegerField(default=0)
    code = models.CharField(max_length=40, help_text="Identifiant utilisé dans les formules")
    libelle = models.CharField(max_length=255)
    unite = models.CharField(max_length=40, blank=True)
    methode = models.CharField(max_length=120, blank=True, help_text="Référence de la méthode (ex. ISO 10523 v2008)")
    critere_texte = models.CharField(max_length=120, blank=True, help_text="Tel qu'imprimé (ex. ≤15, 6,5-8,5, Pas de critère)")
    critere_type = models.CharField(max_length=6, choices=CRITERES, default="AUCUN")
    critere_min = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    critere_max = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    accredite = models.BooleanField(default=False, help_text="Paramètre sous accréditation (**), imprimé en gras")
    secondaire = models.BooleanField(default=False, help_text="Mesure associée (ex. température de mesure), imprimée en petit")
    decimales = models.PositiveSmallIntegerField(null=True, blank=True)
    mode = models.CharField(max_length=6, choices=MODES, default="SAISIE")
    entrees = models.JSONField(default=list, blank=True, help_text="Valeurs brutes du calcul : [{code, libelle, unite}]")
    formule = models.CharField(max_length=500, blank=True)
    parametre = models.ForeignKey("labo_referentiels.ParametreAnalytique", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                  help_text="Paramètre du catalogue : reprise des résultats des fiches de traitement")

    class Meta:
        abstract = True
        ordering = ["ordre", "id"]


class LigneModele(LigneParametre):
    modele = models.ForeignKey(ModeleRapport, on_delete=models.CASCADE, related_name="lignes")
    actif = models.BooleanField(default=True)

    class Meta(LigneParametre.Meta):
        unique_together = ("modele", "code")


class Signataire(models.Model):
    modele = models.ForeignKey(ModeleRapport, on_delete=models.CASCADE, related_name="signataires")
    ordre = models.PositiveSmallIntegerField(default=0)
    fonction = models.CharField(max_length=255)
    nom = models.CharField(max_length=255)
    utilisateur = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", help_text="Compte de la personne (signature scannée)")

    class Meta:
        ordering = ["ordre", "id"]


class Releve(models.Model):
    STATUTS = [("BROUILLON", "En cours de saisie"), ("FINALISE", "Finalisé")]

    suivi = models.OneToOneField("qualite.FETLaboratoire", on_delete=models.CASCADE, related_name="releve")
    modele = models.ForeignKey(ModeleRapport, on_delete=models.PROTECT, related_name="releves")
    statut = models.CharField(max_length=10, choices=STATUTS, default="BROUILLON")
    signataire_fonction = models.CharField(max_length=255, blank=True)
    signataire_nom = models.CharField(max_length=255, blank=True)
    signataire_utilisateur = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    conclusion_generale = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    reference_criteres = models.CharField(max_length=500, blank=True)
    transcription_verifiee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    transcription_verifiee_le = models.DateTimeField(null=True, blank=True)
    finalise_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    finalise_le = models.DateTimeField(null=True, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class ColonneReleve(models.Model):
    releve = models.ForeignKey(Releve, on_delete=models.CASCADE, related_name="colonnes")
    ordre = models.PositiveIntegerField(default=0)
    echantillon = models.ForeignKey("qualite.Echantillon", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    reference = models.CharField(max_length=60)
    descriptif = models.CharField(max_length=255, blank=True)
    localisation = models.CharField(max_length=255, blank=True, help_text="Ex. coordonnées GPS du point de prélèvement")
    date_debut_analyse = models.DateTimeField(null=True, blank=True)
    conclusion = models.TextField(blank=True)

    class Meta:
        ordering = ["ordre", "id"]


class LigneReleve(LigneParametre):
    releve = models.ForeignKey(Releve, on_delete=models.CASCADE, related_name="lignes")
    valeurs = models.JSONField(default=dict, blank=True, help_text="{id_colonne: {saisie, entrees, valeur, brut, erreur, conforme, source}}")
