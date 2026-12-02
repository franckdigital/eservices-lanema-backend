"""Lots A6 (équipements, réactifs et consommables) et A7 (contrôle qualité et non-conformités) du laboratoire d'analyse.

Réutilise les modules existants : metrologie.Equipement (étalonnages, pannes, maintenances), stock.Lot / SortieStock / MouvementStock /
Alerte (réactifs, péremption, quarantaine) et qualite.NonConformite / ActionQualite (actions correctives et préventives).
Les critères d'acceptation, tolérances et fréquences sont saisis par le laboratoire et validés par un responsable : aucune valeur
scientifique n'est fixée ici.
"""
from django.conf import settings
from django.db import models

User = settings.AUTH_USER_MODEL


# ---------------------------------------------------------------- Lot A6 : moyens utilisés pour chaque analyse
class UtilisationMoyen(models.Model):
    TYPES = [("EQUIPEMENT", "Équipement"), ("LOT", "Réactif ou consommable")]

    type_moyen = models.CharField(max_length=10, choices=TYPES)
    fiche = models.ForeignKey("labo_fiches.FicheSaisie", on_delete=models.CASCADE, related_name="utilisations")
    analyse = models.ForeignKey("labo_reception.AnalyseDemandee", on_delete=models.SET_NULL, null=True, blank=True, related_name="utilisations")
    champ = models.CharField(max_length=80, blank=True)
    equipement = models.ForeignKey("metrologie.Equipement", on_delete=models.PROTECT, null=True, blank=True, related_name="utilisations_analyses")
    lot = models.ForeignKey("stock.Lot", on_delete=models.PROTECT, null=True, blank=True, related_name="utilisations_analyses")
    quantite = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    unite = models.CharField(max_length=50, blank=True)
    sortie = models.ForeignKey("stock.SortieStock", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    etat = models.CharField(max_length=255, blank=True, help_text="État du moyen au moment de l'utilisation (étalonnage, péremption)")
    technicien = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    annulee = models.BooleanField(default=False, help_text="Remplacée lors d'une correction de la fiche (stock recrédité)")
    date_heure = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_heure", "-id"]


# ---------------------------------------------------------------- Lot A7 : contrôles qualité analytiques
class CritereControle(models.Model):
    TYPES = [("BLANC", "Blanc analytique"), ("TEMOIN", "Échantillon témoin"), ("CONTROLE_INTERNE", "Contrôle interne (matériau de référence)"),
             ("REPETABILITE", "Répétabilité"), ("REPRODUCTIBILITE", "Reproductibilité"), ("EIL", "Contrôle externe (essai inter-laboratoires)")]
    STATUTS = [("BROUILLON", "Brouillon"), ("VALIDE", "Validé"), ("RETIRE", "Retiré")]

    code = models.CharField(max_length=40, unique=True)
    libelle = models.CharField(max_length=255)
    type_controle = models.CharField(max_length=16, choices=TYPES)
    methode = models.ForeignKey("labo_referentiels.MethodeAnalyse", on_delete=models.PROTECT, related_name="criteres_controle")
    parametre = models.ForeignKey("labo_referentiels.ParametreAnalytique", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    service = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.SET_NULL, null=True, blank=True, related_name="criteres_controle")
    unite = models.CharField(max_length=30, blank=True)
    valeur_cible = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, help_text="Valeur attendue du témoin / du matériau ; valeur assignée en EIL")
    tolerance = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True,
                                    help_text="Écart admissible (témoin, contrôle interne, répétabilité, reproductibilité) ; écart-type pour l'aptitude en EIL")
    tolerance_relative = models.BooleanField(default=False, help_text="Tolérance exprimée en % (de la cible ou de la moyenne)")
    valeur_min = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    valeur_max = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, help_text="Valeur maximale admise (blanc)")
    z_max = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True, help_text="|z| maximal admis en EIL")
    nb_mesures_min = models.PositiveSmallIntegerField(default=1)
    regle_tendance = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Alerte si N contrôles consécutifs sont du même côté de la cible (vide : pas de règle)")
    obligatoire_par_serie = models.BooleanField(default=False, help_text="Un contrôle conforme est exigé avant de soumettre les fiches de la série")
    frequence = models.CharField(max_length=255, blank=True, help_text="Ex. à chaque série, une fois par jour")
    statut = models.CharField(max_length=10, choices=STATUTS, default="BROUILLON")
    saisi_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["methode__code", "code"]

    def __str__(self):
        return f"{self.code} - {self.libelle}"


class ControleQualite(models.Model):
    RESULTATS = [("CONFORME", "Conforme"), ("NON_CONFORME", "Non conforme")]

    numero = models.CharField(max_length=30, unique=True)
    critere = models.ForeignKey(CritereControle, on_delete=models.PROTECT, related_name="controles")
    date_controle = models.DateField()
    service = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    technicien = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="controles_qualite")
    equipement = models.ForeignKey("metrologie.Equipement", on_delete=models.SET_NULL, null=True, blank=True, related_name="controles_qualite")
    valeurs = models.JSONField(default=list, help_text="Mesures brutes")
    valeur_retenue = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    ecart = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True)
    z_score = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    organisme = models.CharField(max_length=255, blank=True, help_text="Organisateur de l'essai inter-laboratoires")
    reference_externe = models.CharField(max_length=120, blank=True, help_text="Référence de la campagne / de l'échantillon EIL")
    operateurs = models.CharField(max_length=255, blank=True, help_text="Opérateurs ou jours comparés (reproductibilité)")
    resultat = models.CharField(max_length=12, choices=RESULTATS)
    detail = models.CharField(max_length=500, blank=True)
    anomalies = models.JSONField(default=list, blank=True)
    analyses = models.ManyToManyField("labo_reception.AnalyseDemandee", blank=True, related_name="controles_qualite")
    non_conformite = models.ForeignKey("qualite.NonConformite", on_delete=models.SET_NULL, null=True, blank=True, related_name="controles_qualite")
    commentaire = models.TextField(blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_controle", "-id"]

    def __str__(self):
        return self.numero


class SuiviNonConformite(models.Model):
    """Traitement d'une non-conformité du laboratoire : analyse des causes, actions (qualite.ActionQualite), clôture."""
    ORIGINES = [("CONTROLE_QUALITE", "Contrôle qualité analytique"), ("EQUIPEMENT", "Équipement"), ("REACTIF", "Réactif"), ("RESULTAT", "Résultat d'analyse"), ("AUTRE", "Autre")]
    STATUTS = [("OUVERTE", "Ouverte"), ("EN_TRAITEMENT", "En traitement"), ("CLOTUREE", "Clôturée")]

    non_conformite = models.OneToOneField("qualite.NonConformite", on_delete=models.CASCADE, related_name="suivi_labo")
    origine = models.CharField(max_length=16, choices=ORIGINES, default="AUTRE")
    statut = models.CharField(max_length=14, choices=STATUTS, default="OUVERTE")
    service = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    analyse_causes = models.TextField(blank=True)
    impact = models.TextField(blank=True, help_text="Analyses et résultats concernés, décision prise")
    commentaire_cloture = models.TextField(blank=True)
    efficacite_verifiee = models.BooleanField(default=False)
    ouverte_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cloturee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cloturee_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
