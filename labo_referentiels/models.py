"""Lot A1 du laboratoire d'analyse (DEA) : référentiels techniques et scientifiques, méthodes versionnées, limites applicables, modèles de fiches.

Ces référentiels sont saisis par les laboratoires et validés par leurs responsables : aucune valeur scientifique (norme, limite, seuil, formule) n'est fournie par le système.
"""
from django.conf import settings
from django.db import models

User = settings.AUTH_USER_MODEL


class DomaineAnalyse(models.Model):
    code = models.CharField(max_length=20, unique=True)
    libelle = models.CharField(max_length=120)
    ordre = models.PositiveSmallIntegerField(default=0)
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["ordre", "libelle"]

    def __str__(self):
        return self.libelle


class FamilleAnalyse(models.Model):
    domaine = models.ForeignKey(DomaineAnalyse, on_delete=models.PROTECT, related_name="familles")
    laboratoire = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.SET_NULL, null=True, blank=True, related_name="familles_analyses")
    code = models.CharField(max_length=30, unique=True)
    libelle = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["domaine__ordre", "libelle"]

    def __str__(self):
        return self.libelle


class UniteMesure(models.Model):
    symbole = models.CharField(max_length=30, unique=True)
    libelle = models.CharField(max_length=120)
    grandeur = models.CharField(max_length=80, blank=True, help_text="Ex. concentration massique, conductivité, dénombrement")
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["symbole"]

    def __str__(self):
        return self.symbole


class Matrice(models.Model):
    code = models.CharField(max_length=30, unique=True)
    libelle = models.CharField(max_length=160)
    type_echantillon = models.ForeignKey("qualite.TypeEchantillon", on_delete=models.SET_NULL, null=True, blank=True, related_name="matrices")
    description = models.TextField(blank=True)
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["libelle"]
        verbose_name_plural = "matrices"

    def __str__(self):
        return self.libelle


class ParametreAnalytique(models.Model):
    TYPES = [("NUMERIQUE", "Valeur numérique"), ("QUALITATIF", "Résultat qualitatif"), ("DENOMBREMENT", "Dénombrement")]

    code = models.CharField(max_length=40, unique=True)
    libelle = models.CharField(max_length=160)
    domaine = models.ForeignKey(DomaineAnalyse, on_delete=models.PROTECT, related_name="parametres")
    famille = models.ForeignKey(FamilleAnalyse, on_delete=models.SET_NULL, null=True, blank=True, related_name="parametres")
    unite_defaut = models.ForeignKey(UniteMesure, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    type_resultat = models.CharField(max_length=15, choices=TYPES, default="NUMERIQUE")
    decimales = models.PositiveSmallIntegerField(default=2, help_text="Nombre de décimales du résultat rendu")
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["domaine__ordre", "libelle"]

    def __str__(self):
        return self.libelle


class Norme(models.Model):
    PORTEES = [("INTERNATIONALE", "Internationale"), ("REGIONALE", "Régionale"), ("NATIONALE", "Nationale"), ("INTERNE", "Interne au LANEMA")]
    STATUTS = [("EN_VIGUEUR", "En vigueur"), ("REMPLACEE", "Remplacée"), ("ANNULEE", "Annulée")]

    reference = models.CharField(max_length=120, unique=True)
    intitule = models.CharField(max_length=255)
    organisme = models.CharField(max_length=80, blank=True)
    portee = models.CharField(max_length=15, choices=PORTEES, default="INTERNATIONALE")
    annee = models.PositiveSmallIntegerField(null=True, blank=True)
    statut = models.CharField(max_length=12, choices=STATUTS, default="EN_VIGUEUR")
    remplacee_par = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="remplace")
    notes = models.TextField(blank=True)
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["reference"]

    def __str__(self):
        return self.reference


class MethodeAnalyse(models.Model):
    code = models.CharField(max_length=40, unique=True)
    intitule = models.CharField(max_length=255)
    domaine = models.ForeignKey(DomaineAnalyse, on_delete=models.PROTECT, related_name="methodes")
    familles = models.ManyToManyField(FamilleAnalyse, blank=True, related_name="methodes")
    laboratoires = models.ManyToManyField("laboratoires.Laboratoire", blank=True, related_name="methodes_analyse")
    accreditee = models.BooleanField(default=False, help_text="Méthode sous accréditation")
    actif = models.BooleanField(default=True)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} · {self.intitule}"


class VersionMethode(models.Model):
    STATUTS = [("BROUILLON", "Brouillon"), ("EN_VALIDATION", "En validation"), ("VALIDEE", "Validée"), ("OBSOLETE", "Obsolète")]

    methode = models.ForeignKey(MethodeAnalyse, on_delete=models.CASCADE, related_name="versions")
    numero = models.PositiveIntegerField()
    statut = models.CharField(max_length=14, choices=STATUTS, default="BROUILLON")
    date_effet = models.DateField(null=True, blank=True)
    date_fin = models.DateField(null=True, blank=True)
    principe = models.TextField(blank=True)
    domaine_application = models.TextField(blank=True)
    precautions = models.TextField(blank=True, help_text="Précautions de sécurité et d'hygiène")
    normes = models.ManyToManyField(Norme, blank=True, related_name="versions_methodes")
    motif = models.CharField(max_length=255, blank=True, help_text="Raison de cette version")
    motif_rejet = models.TextField(blank=True)
    redigee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    validee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    validee_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["methode", "-numero"]
        unique_together = [("methode", "numero")]


class EtapeProtocole(models.Model):
    version = models.ForeignKey(VersionMethode, on_delete=models.CASCADE, related_name="etapes")
    ordre = models.PositiveSmallIntegerField(default=1)
    libelle = models.CharField(max_length=255)
    detail = models.TextField(blank=True)
    duree_minutes = models.PositiveIntegerField(null=True, blank=True)
    point_critique = models.BooleanField(default=False)

    class Meta:
        ordering = ["version", "ordre", "id"]


class ParametreMethode(models.Model):
    version = models.ForeignKey(VersionMethode, on_delete=models.CASCADE, related_name="parametres")
    parametre = models.ForeignKey(ParametreAnalytique, on_delete=models.PROTECT, related_name="+")
    unite = models.ForeignKey(UniteMesure, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    limite_detection = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    limite_quantification = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    plage_min = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    plage_max = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    decimales = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Remplace le nombre de décimales du paramètre pour cette méthode")
    ordre = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ["version", "ordre", "id"]
        unique_together = [("version", "parametre")]


class LimiteApplicable(models.Model):
    TYPES = [("MAX", "Maximum admissible"), ("MIN", "Minimum requis"), ("PLAGE", "Plage admissible"), ("ABSENCE", "Absence exigée")]
    STATUTS = [("BROUILLON", "Brouillon"), ("VALIDEE", "Validée"), ("ABROGEE", "Abrogée")]

    parametre = models.ForeignKey(ParametreAnalytique, on_delete=models.PROTECT, related_name="limites")
    matrice = models.ForeignKey(Matrice, on_delete=models.PROTECT, null=True, blank=True, related_name="limites", help_text="Vide : toutes matrices")
    norme = models.ForeignKey(Norme, on_delete=models.SET_NULL, null=True, blank=True, related_name="limites")
    reference_texte = models.CharField(max_length=255, blank=True, help_text="Texte réglementaire ou cahier des charges si ce n'est pas une norme")
    type_limite = models.CharField(max_length=10, choices=TYPES, default="MAX")
    valeur_min = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    valeur_max = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    unite = models.ForeignKey(UniteMesure, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    mention = models.CharField(max_length=255, blank=True, help_text="Ex. absence dans 25 g")
    date_effet = models.DateField()
    date_fin = models.DateField(null=True, blank=True)
    statut = models.CharField(max_length=10, choices=STATUTS, default="BROUILLON")
    saisi_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    validee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    validee_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["parametre__libelle", "matrice__libelle", "-date_effet"]


class ModeleFiche(models.Model):
    TYPES = [("EXCEL", "Excel"), ("WORD", "Word")]
    CATEGORIES = [("PREPARATION", "Préparation des échantillons"), ("PESEE", "Pesée"), ("MANIPULATION", "Manipulation"), ("DOSAGE", "Dosage"), ("PH", "Détermination du pH"),
                  ("MICROBIOLOGIE", "Analyse microbiologique"), ("PHYSICOCHIMIE", "Analyse physico-chimique"), ("CHIMIE", "Analyse chimique"), ("CALCUL", "Calcul des résultats"),
                  ("CAHIER", "Cahier de laboratoire"), ("AUTRE", "Autre")]

    code = models.CharField(max_length=40, unique=True)
    titre = models.CharField(max_length=255)
    type_document = models.CharField(max_length=5, choices=TYPES)
    categorie = models.CharField(max_length=15, choices=CATEGORIES, default="AUTRE")
    methode = models.ForeignKey(MethodeAnalyse, on_delete=models.SET_NULL, null=True, blank=True, related_name="modeles")
    famille = models.ForeignKey(FamilleAnalyse, on_delete=models.SET_NULL, null=True, blank=True, related_name="modeles")
    laboratoire = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.SET_NULL, null=True, blank=True, related_name="modeles_fiches")
    actif = models.BooleanField(default=True)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["categorie", "code"]


class VersionModeleFiche(models.Model):
    STATUTS = [("BROUILLON", "Brouillon"), ("VALIDE", "Validé"), ("OBSOLETE", "Obsolète")]

    modele = models.ForeignKey(ModeleFiche, on_delete=models.CASCADE, related_name="versions")
    numero = models.PositiveIntegerField()
    fichier = models.FileField(upload_to="labo/modeles/%Y/")
    nom_original = models.CharField(max_length=255, blank=True)
    hash_sha256 = models.CharField(max_length=64, blank=True)
    taille = models.PositiveBigIntegerField(default=0)
    statut = models.CharField(max_length=10, choices=STATUTS, default="BROUILLON")
    commentaire = models.CharField(max_length=255, blank=True)
    analyse = models.JSONField(default=dict, blank=True)
    depose_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    validee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    validee_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["modele", "-numero"]
        unique_together = [("modele", "numero")]


class ImportFichier(models.Model):
    """Ancien fichier Excel ou Word d'un technicien, analysé automatiquement avant d'être rattaché à un modèle de fiche."""

    STATUTS = [("ANALYSE", "Analysé"), ("RATTACHE", "Rattaché à un modèle"), ("REJETE", "Rejeté")]

    fichier = models.FileField(upload_to="labo/imports/%Y/")
    nom_original = models.CharField(max_length=255)
    type_document = models.CharField(max_length=5, choices=ModeleFiche.TYPES)
    hash_sha256 = models.CharField(max_length=64)
    taille = models.PositiveBigIntegerField(default=0)
    analyse = models.JSONField(default=dict, blank=True)
    statut = models.CharField(max_length=10, choices=STATUTS, default="ANALYSE")
    modele_version = models.ForeignKey(VersionModeleFiche, on_delete=models.SET_NULL, null=True, blank=True, related_name="imports")
    note = models.CharField(max_length=255, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
